"""Grid fitting of one opened spectrum against the imported NPZ model grids.

This adapts the web viewer's grid search (`grid_catalog`, `grid_jobs`) to a
spectrum read by `spectrum_files`: it builds the observed-spectrum payload the
fitter expects, runs the search in a `JobStore` job, and turns a result into a
model spectrum plus the display transform that reproduces the fitted curve.
The fit uses the spectrum as read from its file, before any display transform.
"""

from __future__ import annotations

import math
import time
from functools import lru_cache
from pathlib import Path

import numpy as np

from .display import DisplayTransform
from .grid_catalog import discover_grid_fit_candidates
from .grid_config import (GRID_FIT_SOURCE_BOSZ, GRID_FIT_SOURCE_PHOENIX, GRID_FIT_SOURCE_POWR,
                          GRID_FIT_SOURCE_TLUSTY, TLUSTY_CONFIDENCE_PARAM_SPECS, grid_fit_source_label,
                          npz_grid_root_path)
from .grid_fitting import build_tlusty_model_series
from .grid_jobs import grid_search_job_create, run_upload_grid_search_job
from .options import normalize_fit_bounds
from .spectrum_files import SpectrumFile

IMPORTED_GRID_SOURCES = (GRID_FIT_SOURCE_TLUSTY, GRID_FIT_SOURCE_BOSZ, GRID_FIT_SOURCE_PHOENIX,
                         GRID_FIT_SOURCE_POWR)
# Result fields worth keeping in a session; the rest are search diagnostics.
RESULT_KEYS = ("fit_source", "model_name", "model_path", "rmse", "chi2", "dof", "points", "fit_params",
               "grid_params", "grid_metadata", "spectrum_relpath", "continuum_relpath")


def fit_mode(spectrum: SpectrumFile) -> str:
    """The fitter's mode name: "both" fits absolute flux, "normalized" line profiles."""
    return "both" if spectrum.flux_mode == "absolute" else "normalized"


def available_grids(mode: str, config: dict | None = None) -> list[tuple[str, str, int]]:
    """Installed grids with candidates for *mode*: (source, label, count).

    Counts the models `grid_models` lists, which is far cheaper than the web
    viewer's inventory (both modes of every grid and a directory walk).
    """
    counts = ((source, len(grid_models(source, mode, config)[0])) for source in IMPORTED_GRID_SOURCES)
    return [(source, source.upper(), count) for source, count in counts if count]


def default_fit_bounds(mode: str, source: str) -> dict[str, tuple[float, float]]:
    return normalize_fit_bounds({}, mode=mode, fit_source=source)


def observed_for_fit(spectrum: SpectrumFile, wavelength_range: tuple[float, float] | None = None) -> dict:
    """The upload-style payload the fitter reads, optionally cropped to a range."""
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
    return observed


def create_fit_job(store, spectrum: SpectrumFile, *, source: str, bounds: dict,
                   wavelength_range: tuple[float, float] | None, pattern: str = "") -> str:
    """Register a running job; `run_fit_job` then discovers candidates and fits them."""
    return grid_search_job_create(
        store, upload_token=str(spectrum.path), fit_source=source, mode=fit_mode(spectrum), fit_bounds=bounds,
        fit_wavelength_range=wavelength_range, model_name_pattern=pattern, total_models=0,
        wavelength_medium=spectrum.medium)


def run_fit_job(store, job_id: str, spectrum: SpectrumFile, *, source: str, bounds: dict,
                wavelength_range: tuple[float, float] | None, pattern: str = "", pool_size: int = 0,
                config: dict | None = None) -> None:
    """Run a whole search in the calling thread, reporting through *store*."""
    def fail(message):
        store.update(job_id, status="failed", error=message, finished_at=time.time())

    mode = fit_mode(spectrum)
    try:
        observed = observed_for_fit(spectrum, wavelength_range)
        candidates, error = discover_grid_fit_candidates(
            config or {}, fit_source=source, mode=mode, basepath="", summary_cache_db="",
            model_name_pattern=pattern, observed=observed, fit_bounds=bounds)
    except Exception as exc:
        fail(str(exc))
        return
    if error or not candidates:
        fail(error or f"No {grid_fit_source_label(source)} models to fit.")
        return
    store.update(job_id, total=len(candidates))
    x = observed["wavelength"]
    run_upload_grid_search_job(
        store, job_id, upload_token=str(spectrum.path), fit_source=source, mode=mode, observed=observed,
        fit_bounds=bounds, fit_wavelength_range=wavelength_range, model_name_pattern=pattern,
        model_candidates=candidates, lambda_min=min(x), lambda_max=max(x), max_pool_size=pool_size)


def session_result(item: dict) -> dict:
    return {key: item[key] for key in RESULT_KEYS if key in item}


def fitted_transform(item: dict, mode: str) -> DisplayTransform:
    """The display transform that reproduces the fitted model curve.

    The NPZ fits use a free flux normalization (distance stays 1 kpc), and
    only absolute fits redden; the fitter uses R_V = 3.1.
    """
    params = item.get("fit_params") or {}
    scale = float(params.get("normalization", 1.0))/float(params.get("distance_kpc", 1.0))**2
    return DisplayTransform(
        redshift=float(params.get("redshift", 0.0)), broadening_km_s=float(params.get("broadening_km_s", 0.0)),
        ebv=float(params.get("ebv", 0.0)) if mode == "both" else 0.0, r_v=3.1,
        log_scale=math.log10(scale) if mode == "both" and scale > 0 else 0.0)


def model_reference(item: dict, mode: str) -> dict:
    """What a session needs to load a fitted model again."""
    return {"source": str(item["fit_source"]), "name": str(item.get("model_path") or item["model_name"]),
            "spectrum_relpath": str(item["spectrum_relpath"]),
            "continuum_relpath": str(item.get("continuum_relpath") or ""), "mode": mode}


def load_grid_model(reference: dict, config: dict | None = None) -> SpectrumFile:
    """A grid model spectrum on its vacuum axis, as the fitter used it."""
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


# Parameters a grid model may carry: key, column title.
MODEL_COLUMNS = (("teff_k", "Teff"), ("log_g", "log g"), ("z_over_zsun", "Z/Z☉"), ("metallicity_dex", "[M/H]"),
                 ("alpha_dex", "[α/M]"), ("carbon_dex", "[C/M]"), ("vturb_km_s", "vturb"),
                 ("r_trans_rsun", "Rt"), ("log_mdot_msun_yr", "log Ṁ"), ("v_inf_km_s", "v∞"),
                 ("atmosphere_family", "family"), ("spectrum_label", "part"))


def grid_models(source: str, mode: str, config: dict | None = None) -> tuple[list[dict], str | None]:
    """Every model of a grid usable in *mode*, with the fields `model_reference` needs.

    Cached until the grid's models.csv changes; treat the model dicts as read-only.
    """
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


def model_values(model: dict) -> dict:
    """A grid model's parameters by `MODEL_COLUMNS` key; missing ones are left out."""
    params = model.get("grid_params") or model.get("tlusty_params") or {}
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
    params = item.get("grid_params") or {}
    parts = []
    for spec in TLUSTY_CONFIDENCE_PARAM_SPECS:
        value = params.get(spec["key"])
        if isinstance(value, int | float):
            parts.append(f"{spec['label']} {value:g}" + (f" {spec['unit']}" if spec["unit"] else ""))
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
