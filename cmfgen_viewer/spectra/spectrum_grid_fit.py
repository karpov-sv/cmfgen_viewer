"""Grid fitting and browsing of model grids for an opened spectrum.

This adapts the web viewer's grid search (`grid_catalog`, `grid_jobs`) to a
spectrum read by `spectrum_files`: it builds the observed-spectrum payload the
fitter expects, runs the search in a `JobStore` job, and turns a result into a
model spectrum plus the display transform that reproduces the fitted curve.
The fit uses the spectrum as read from its file, before any display transform.

Grids are named by a key: an imported grid by its source ("tlusty", "bosz",
...), and a CMFGEN grid by "cmfgen:" plus a model root. CMFGEN grids are the
roots in the model summary cache that the web viewer builds; as there, they
list only models summarized in it, never by crawling the file system.
"""

from __future__ import annotations

import fnmatch
import math
import time
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..core.locations import SUMMARY_CACHE_DB
from ..core.paths import resolve_path
from .display import DisplayTransform
from .fit_regions import validate_fit_region_samples
from .grid_catalog import cmfgen_fit_params_payload, discover_grid_fit_candidates
from .grid_config import (GRID_FIT_SOURCE_BOSZ, GRID_FIT_SOURCE_CMFGEN, GRID_FIT_SOURCE_PHOENIX,
                          GRID_FIT_SOURCE_POWR, GRID_FIT_SOURCE_TLUSTY, TLUSTY_CONFIDENCE_PARAM_SPECS,
                          grid_fit_source_label, npz_grid_root_path)
from .grid_fitting import build_tlusty_model_series
from .grid_jobs import grid_search_job_create, run_upload_grid_search_job
from .io import discover_final_spectrum_files, load_obs_spectrum
from .options import normalize_fit_bounds
from .spectrum_files import SpectrumFile
from .summary_cache import list_model_summaries, list_model_summary_namespaces
from .transforms import build_model_series_for_fit

IMPORTED_GRID_SOURCES = (GRID_FIT_SOURCE_TLUSTY, GRID_FIT_SOURCE_BOSZ, GRID_FIT_SOURCE_PHOENIX,
                         GRID_FIT_SOURCE_POWR)
CMFGEN_KEY_PREFIX = "cmfgen:"
# Result fields worth keeping in a session; the rest are search diagnostics.
RESULT_KEYS = ("fit_source", "model_name", "model_path", "rmse", "chi2", "dof", "points", "fit_params",
               "grid_params", "grid_metadata", "spectrum_relpath", "continuum_relpath", "cmfgen_params",
               "fin", "model_dir", "window_scores")
# CMFGEN fits crop the model spectra to the observed range widened by this
# fraction, leaving room for the fitted velocity shift.
CMFGEN_RANGE_PADDING = 0.05


def cmfgen_grid_key(basepath: str) -> str:
    return CMFGEN_KEY_PREFIX + str(basepath)


def grid_source(key: str) -> str:
    """The fitter's source name for a grid key."""
    return GRID_FIT_SOURCE_CMFGEN if key.startswith(CMFGEN_KEY_PREFIX) else key


def grid_label(key: str) -> str:
    """"TLUSTY", or "CMFGEN" with the last two folders of the model root."""
    if not key.startswith(CMFGEN_KEY_PREFIX):
        return key.upper()
    return "CMFGEN " + "/".join(Path(key.removeprefix(CMFGEN_KEY_PREFIX)).parts[-2:])


def _summary_db(config: dict | None) -> Path:
    return Path((config or {}).get("summary_cache_db") or SUMMARY_CACHE_DB)


def fit_mode(spectrum: SpectrumFile) -> str:
    """The fitter's mode name: "both" fits absolute flux, "normalized" line profiles."""
    return "both" if spectrum.flux_mode == "absolute" else "normalized"


def available_grids(mode: str, config: dict | None = None) -> list[tuple[str, str, int]]:
    """Grids with models for *mode*: (key, label, count), imported grids first.

    Counts the models `grid_models` lists, which is far cheaper than the web
    viewer's inventory (both modes of every grid and a directory walk).
    """
    keys = list(IMPORTED_GRID_SOURCES)
    database = _summary_db(config)
    if database.is_file():  # connecting would create an empty cache
        keys += [cmfgen_grid_key(row["basepath"]) for row in list_model_summary_namespaces(str(database))]
    counts = ((key, len(grid_models(key, mode, config)[0])) for key in keys)
    return [(key, grid_label(key), count) for key, count in counts if count]


def default_fit_bounds(mode: str, source: str) -> dict[str, tuple[float, float]]:
    return normalize_fit_bounds({}, mode=mode, fit_source=grid_source(source))


def observed_for_fit(spectrum: SpectrumFile, wavelength_range: tuple[float, float] | None = None,
                     regions: dict | None = None) -> dict:
    """The upload-style payload the fitter reads, optionally cropped to a range.

    *regions* (from `parse_fit_regions`: windows and exclusions, in the file's
    wavelengths) restrict the fitted samples, as in the web viewer's grid fit.
    """
    x, y, err = spectrum.wavelength, spectrum.flux, spectrum.flux_err
    if wavelength_range is not None:
        keep = (x >= min(wavelength_range)) & (x <= max(wavelength_range))
        x, y = x[keep], y[keep]
        err = err[keep] if err is not None else None
    if np.count_nonzero(np.isfinite(y)) < 2:
        raise ValueError("Too few valid points in the fit range")
    observed = {"name": spectrum.name, "wavelength": x.tolist(), "flux": y.tolist(),
                "flux_mode": spectrum.flux_mode, "wavelength_medium": spectrum.medium,
                "observation_type": "spectrum"}
    if err is not None:
        observed["flux_err"] = [float(v) if math.isfinite(v) else None for v in err]
    if regions and (regions.get("windows") or regions.get("exclusions")):
        validate_fit_region_samples(x, regions)
        observed["fit_regions"] = regions
    return observed


def create_fit_job(store, spectrum: SpectrumFile, *, source: str, bounds: dict,
                   wavelength_range: tuple[float, float] | None, pattern: str = "",
                   regions: dict | None = None) -> str:
    """Register a running job; `run_fit_job` then discovers candidates and fits them."""
    return grid_search_job_create(
        store, upload_token=str(spectrum.path), fit_source=grid_source(source), mode=fit_mode(spectrum),
        fit_bounds=bounds,
        fit_wavelength_range=wavelength_range, model_name_pattern=pattern, total_models=0,
        fit_regions=regions, wavelength_medium=spectrum.medium)


def run_fit_job(store, job_id: str, spectrum: SpectrumFile, *, source: str, bounds: dict,
                wavelength_range: tuple[float, float] | None, pattern: str = "", pool_size: int = 0,
                config: dict | None = None, regions: dict | None = None) -> None:
    """Run a whole search in the calling thread, reporting through *store*.

    *source* is a grid key. CMFGEN model spectra are read cropped to the
    observed range plus a margin for the fitted velocity.
    """
    def fail(message):
        store.update(job_id, status="failed", error=message, finished_at=time.time())

    mode, base = fit_mode(spectrum), grid_source(source)
    try:
        observed = observed_for_fit(spectrum, wavelength_range, regions)
        if base == GRID_FIT_SOURCE_CMFGEN:
            candidates, error = grid_models(source, mode, config)
            candidates = [c for c in candidates if not pattern or fnmatch.fnmatch(c["model_name"], pattern)]
            if not candidates and not error:
                error = f"No {grid_label(source)} models matched '{pattern}'."
        else:
            candidates, error = discover_grid_fit_candidates(
                config or {}, fit_source=base, mode=mode, basepath="", summary_cache_db="",
                model_name_pattern=pattern, observed=observed, fit_bounds=bounds)
    except Exception as exc:
        fail(str(exc))
        return
    if error or not candidates:
        fail(error or f"No {grid_fit_source_label(base)} models to fit.")
        return
    store.update(job_id, total=len(candidates))
    x = observed["wavelength"]
    run_upload_grid_search_job(
        store, job_id, upload_token=str(spectrum.path), fit_source=base, mode=mode, observed=observed,
        fit_bounds=bounds, fit_wavelength_range=wavelength_range, model_name_pattern=pattern,
        model_candidates=candidates, lambda_min=min(x)*(1 - CMFGEN_RANGE_PADDING),
        lambda_max=max(x)*(1 + CMFGEN_RANGE_PADDING), max_pool_size=pool_size)


def session_result(item: dict, source: str | None = None) -> dict:
    """The fields of a result to keep; a CMFGEN result from grid *source* gains its model folder."""
    result = {key: item[key] for key in RESULT_KEYS if key in item}
    if source and source.startswith(CMFGEN_KEY_PREFIX) and "model_dir" not in result:
        result["model_dir"] = str(Path(source.removeprefix(CMFGEN_KEY_PREFIX))/str(item.get("model_path", "")))
    return result


def fitted_transform(item: dict, mode: str) -> DisplayTransform:
    """The display transform that reproduces the fitted model curve.

    The NPZ fits use a free flux normalization (distance stays 1 kpc), CMFGEN
    fits a distance to the models' 1 kpc flux; only absolute fits redden, and
    the fitter uses R_V = 3.1.
    """
    params = item.get("fit_params") or {}
    scale = float(params.get("normalization", 1.0))/float(params.get("distance_kpc", 1.0))**2
    return DisplayTransform(
        redshift=float(params.get("redshift", 0.0)), broadening_km_s=float(params.get("broadening_km_s", 0.0)),
        ebv=float(params.get("ebv", 0.0)) if mode == "both" else 0.0, r_v=3.1,
        log_scale=math.log10(scale) if mode == "both" and scale > 0 else 0.0)


def model_reference(item: dict, mode: str) -> dict:
    """What a session needs to load a fitted model again."""
    if item["fit_source"] == GRID_FIT_SOURCE_CMFGEN:
        return {"source": GRID_FIT_SOURCE_CMFGEN, "name": f"cmfgen/{item.get('model_path') or item['model_name']}",
                "model_dir": str(item["model_dir"]), "fin": str(item.get("fin") or ""), "mode": mode}
    return {"source": str(item["fit_source"]), "name": str(item.get("model_path") or item["model_name"]),
            "spectrum_relpath": str(item["spectrum_relpath"]),
            "continuum_relpath": str(item.get("continuum_relpath") or ""), "mode": mode}


def load_grid_model(reference: dict, config: dict | None = None) -> SpectrumFile:
    """A grid model spectrum on its vacuum axis, as the fitter used it."""
    if reference["source"] == GRID_FIT_SOURCE_CMFGEN:
        return _load_cmfgen_model(reference)
    root = npz_grid_root_path(config or {}, reference["source"])
    spectrum = (root/reference["spectrum_relpath"]).resolve()
    continuum = (root/reference["continuum_relpath"]).resolve() if reference.get("continuum_relpath") else None
    for path in (spectrum, continuum):
        if path is not None and not path.is_relative_to(root):
            raise ValueError(f"Model file is outside the grid: {path}")
    x, y, error = build_tlusty_model_series(mode=reference["mode"], spectrum_path=spectrum,
                                            continuum_path=continuum, as_arrays=True)
    if error:
        raise ValueError(error)
    flux_mode = "absolute" if reference["mode"] == "both" else "normalized"
    return SpectrumFile(Path(spectrum), reference["name"], "model", np.asarray(x, dtype=float),
                        np.asarray(y, dtype=float), "vacuum", flux_mode, format="npz")


def _load_cmfgen_model(reference: dict) -> SpectrumFile:
    """The fitted final spectrum (F_λ at 1 kpc), or its ratio to obs_cont for normalized fits."""
    model_dir = Path(reference["model_dir"])
    files = discover_final_spectrum_files(model_dir)
    if files is None:
        raise ValueError(f"No obs/obs_fin* with obs/obs_cont in {model_dir}")
    named = [path for path in files["fin_files"] if path.name == reference.get("fin")]
    final_path = named[0] if named else files["fin_files"][0]
    normalized = reference["mode"] != "both"
    final = load_obs_spectrum(final_path, as_arrays=True)
    continuum = load_obs_spectrum(files["obs_cont"], as_arrays=True) if normalized else {}
    series = build_model_series_for_fit(continuum, final, mode=reference["mode"])
    if series is None:
        raise ValueError(f"{final_path} has no usable spectrum")
    return SpectrumFile(final_path, reference["name"], "model", np.asarray(series[0], dtype=float),
                        np.asarray(series[1], dtype=float), "vacuum", "normalized" if normalized else "absolute",
                        format="cmfgen-obs")


# Parameters a grid model may carry: key, column title.
MODEL_COLUMNS = (("teff_k", "Teff"), ("log_g", "log g"), ("luminosity", "L/L☉"),
                 ("z_over_zsun", "Z/Z☉"), ("metallicity_dex", "[M/H]"),
                 ("alpha_dex", "[α/M]"), ("carbon_dex", "[C/M]"), ("vturb_km_s", "vturb"),
                 ("r_trans_rsun", "Rt"), ("log_mdot_msun_yr", "log Ṁ"), ("v_inf_km_s", "v∞"),
                 ("atmosphere_family", "family"), ("spectrum_label", "part"))


def grid_models(source: str, mode: str, config: dict | None = None) -> tuple[list[dict], str | None]:
    """Every model of a grid (by key) usable in *mode*, with the fields `model_reference` needs.

    Cached until the grid's models.csv (or the summary cache) changes; treat
    the model dicts as read-only.
    """
    if source.startswith(CMFGEN_KEY_PREFIX):
        database = _summary_db(config)
        try:
            stat = database.stat()
        except OSError:
            return [], "The model summary cache does not exist; build model summaries in the web viewer."
        models, error = _cmfgen_models(source.removeprefix(CMFGEN_KEY_PREFIX), str(database),
                                       (stat.st_mtime_ns, stat.st_size))
        return list(models), error
    root = npz_grid_root_path(config or {}, source)
    try:
        stat = (root/"models.csv").stat()
        signature = (stat.st_mtime_ns, stat.st_size)
    except OSError:
        signature = None
    models, error = _grid_models(source, mode, str(root), signature)
    return list(models), error


@lru_cache(maxsize=16)
def _grid_models(source: str, mode: str, root: str, signature) -> tuple[tuple[dict, ...], str | None]:
    models, error = discover_grid_fit_candidates({f"{source}_root": root}, fit_source=source, mode=mode,
                                                 basepath="", summary_cache_db="", model_name_pattern="")
    return tuple(models), error


@lru_cache(maxsize=16)
def _cmfgen_models(basepath: str, database: str, signature) -> tuple[tuple[dict, ...], str | None]:
    """Summarized models of a root with obs/obs_fin* and obs/obs_cont (both fitting modes need them)."""
    models, missing = [], 0
    for row in list_model_summaries(database, basepath=basepath):
        relpath, summary = row["path"], row["summary"]
        try:
            model_dir = resolve_path(basepath, relpath)
        except FileNotFoundError:
            missing += 1
            continue
        files = discover_final_spectrum_files(model_dir)
        if files is None:
            missing += 1
            continue
        mdot = summary.mass_loss_rate
        params = {"teff_k": summary.effective_temperature, "log_g": summary.log_g,
                  "luminosity": summary.luminosity, "v_inf_km_s": summary.terminal_velocity,
                  "log_mdot_msun_yr": round(math.log10(mdot), 3) if mdot and mdot > 0 else None}
        models.append({
            "fit_source": GRID_FIT_SOURCE_CMFGEN, "model_name": relpath, "model_path": relpath,
            "model_relpath": relpath, "model_path_str": str(model_dir), "model_dir": str(model_dir),
            "fin": files["fin_files"][0].name, "cmfgen_params": cmfgen_fit_params_payload(params),
            "grid_params": {key: value for key, value in params.items() if value is not None},
        })
    error = None if models else (f"No summarized model under {basepath} has obs/obs_fin and obs/obs_cont"
                                 + (f" ({missing} without them or missing)." if missing else "."))
    return tuple(models), error


def model_values(model: dict) -> dict:
    """A grid model's parameters by `MODEL_COLUMNS` key; missing ones are left out."""
    params = model.get("grid_params") or model.get("tlusty_params") or model.get("cmfgen_params") or {}
    metadata = model.get("grid_metadata") or {}
    values = {**metadata, **params, "spectrum_label": model.get("spectrum_label")}
    return {key: values[key] for key, _ in MODEL_COLUMNS if values.get(key) not in (None, "")}


def model_columns(models: list[dict]) -> list[tuple[str, str]]:
    """The columns that tell *models* apart; Z/Z☉ only when [M/H] is absent."""
    seen = {key: set() for key, _ in MODEL_COLUMNS}
    for model in models:
        for key, value in model_values(model).items():
            seen[key].add(value)
    varying = [(key, label) for key, label in MODEL_COLUMNS if len(seen[key]) > 1]
    if any(key == "metallicity_dex" for key, _ in varying):
        varying = [(key, label) for key, label in varying if key != "z_over_zsun"]
    return varying


def grid_params_label(item: dict) -> str:
    """Grid parameters of a result, e.g. "Teff 30000 K, log g 4.0"."""
    params = item.get("grid_params") or item.get("cmfgen_params") or {}
    parts = []
    for spec in TLUSTY_CONFIDENCE_PARAM_SPECS:
        value = params.get(spec["key"])
        if isinstance(value, int | float):
            parts.append(f"{spec['label']} {value:g}" + (f" {spec['unit']}" if spec["unit"] else ""))
        if spec["key"] == "log_g" and isinstance(params.get("luminosity"), int | float):
            parts.append(f"L {params['luminosity']:.4g} L☉")
    metadata = item.get("grid_metadata") or {}
    for key, label in (("metallicity_dex", "[M/H]"), ("alpha_dex", "[α/M]"), ("carbon_dex", "[C/M]")):
        value = metadata.get(key)
        if key == "metallicity_dex" and isinstance(params.get("z_over_zsun"), int | float):
            continue  # the same quantity as Z/Zsun
        if isinstance(value, int | float) and (value or key == "metallicity_dex"):
            parts.append(f"{label} {value:+g}")
    return ", ".join(parts)


def reduced_chi2(item: dict) -> float | None:
    chi2, dof = item.get("chi2"), item.get("dof")
    if isinstance(chi2, int | float) and isinstance(dof, int | float) and dof > 0:
        return float(chi2)/float(dof)
    return None
