"""Best-fit grid model overlays for an uploaded spectrum's plot."""

from __future__ import annotations

import math
from pathlib import Path

from ..core.paths import resolve_path
from .grid_config import (
    GRID_FIT_SOURCE_CMFGEN,
    GRID_FIT_SOURCE_TLUSTY,
    NPZ_GRID_FIT_SOURCES,
    grid_fit_source_label,
    normalize_grid_fit_source,
    npz_grid_root_path,
)
from .grid_fitting import build_tlusty_model_series
from .io import discover_final_spectrum_files, load_obs_spectrum
from .observed_spectrum import is_valid_upload_token, list_upload_manifests
from .options import normalize_transform_params, spectrum_lambda_bounds
from .plots import build_final_model_series
from .transforms import apply_spectrum_transform
from .upload_loading import load_upload, upload_root_path, upload_source_path


def _finite_wavelength_bounds(values: object) -> tuple[float, float] | None:
    if not isinstance(values, list):
        return None
    min_value = math.inf
    max_value = -math.inf
    count = 0
    for raw in values:
        if not isinstance(raw, int | float):
            continue
        numeric = float(raw)
        if not math.isfinite(numeric) or numeric <= 0:
            continue
        count += 1
        if numeric < min_value:
            min_value = numeric
        if numeric > max_value:
            max_value = numeric
    if count < 2 or not math.isfinite(min_value) or not math.isfinite(max_value) or min_value >= max_value:
        return None
    return min_value, max_value


def _observed_overlay_wavelength_bounds(observed: dict[str, object]) -> tuple[float, float] | None:
    base_bounds = _finite_wavelength_bounds(observed.get("wavelength"))
    if base_bounds is None:
        return None

    observation_type = str(observed.get("observation_type", "")).strip().lower()
    if observation_type != "photometry":
        return base_bounds

    wavelength = observed.get("wavelength")
    band_width = observed.get("band_width")
    if not isinstance(wavelength, list) or not isinstance(band_width, list):
        return base_bounds

    min_value = math.inf
    max_value = -math.inf
    count = 0
    for index, wave_raw in enumerate(wavelength):
        if not isinstance(wave_raw, int | float):
            continue
        center = float(wave_raw)
        if not math.isfinite(center) or center <= 0.0:
            continue
        width = 0.0
        if index < len(band_width):
            width_raw = band_width[index]
            if isinstance(width_raw, int | float):
                width_value = float(width_raw)
                if math.isfinite(width_value) and width_value > 0.0:
                    width = width_value
        half_width = 0.5 * width
        lo = max(0.0, center - half_width)
        hi = center + half_width
        if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
            continue
        count += 1
        if lo < min_value:
            min_value = lo
        if hi > max_value:
            max_value = hi

    if count > 0 and math.isfinite(min_value) and math.isfinite(max_value) and min_value < max_value:
        return min_value, max_value
    return base_bounds


def _build_tlusty_overlay_trace(
    *,
    config: dict[str, object],
    model_entry: dict[str, object],
    mode: str,
    fit_params: dict[str, float],
    observed_min: float,
    observed_max: float,
    wavelength_medium: str = "vacuum",
    native: bool = False,
) -> tuple[dict[str, object] | None, str | None]:
    fit_source = normalize_grid_fit_source(model_entry.get("fit_source", GRID_FIT_SOURCE_TLUSTY))
    source_label = grid_fit_source_label(fit_source)
    tlusty_root = npz_grid_root_path(config, fit_source)
    spectrum_relpath = str(model_entry.get("spectrum_relpath", model_entry.get("tlusty_spectrum_relpath", ""))).strip().strip("/")
    if not spectrum_relpath:
        return None, f"Best-fit {source_label} model is missing spectrum path metadata."
    spectrum_path = (tlusty_root / spectrum_relpath).resolve()
    continuum_relpath = str(model_entry.get("continuum_relpath", model_entry.get("tlusty_continuum_relpath", ""))).strip().strip("/")
    continuum_path = (tlusty_root / continuum_relpath).resolve() if continuum_relpath else None
    if not spectrum_path.is_relative_to(tlusty_root) or (continuum_path and not continuum_path.is_relative_to(tlusty_root)):
        return None, "Grid spectrum path is outside its configured root."

    model_x, model_y, series_error = build_tlusty_model_series(
        mode=mode,
        spectrum_path=spectrum_path,
        continuum_path=continuum_path,
        max_points=0,
    )
    if series_error:
        return None, series_error.replace("TLUSTY", source_label)
    if not isinstance(model_x, list) or not isinstance(model_y, list):
        return None, f"Could not prepare {source_label} model series for overlay."

    if native:
        return {"frame": "model_vacuum", "fit_source": fit_source,
                "model_path": model_entry.get("model_path", ""), "fit_params": fit_params,
                "rmse": model_entry.get("rmse"), "x": model_x, "y": model_y}, None

    transformed = apply_spectrum_transform(
        model_x,
        model_y,
        mode=mode,
        redshift=fit_params["redshift"],
        broadening_km_s=fit_params["broadening_km_s"],
        ebv=fit_params["ebv"],
        distance_kpc=fit_params["distance_kpc"],
        normalization=fit_params.get("normalization", 1.0),
        wavelength_medium=wavelength_medium,
    )
    if transformed is None:
        return None, f"Could not transform {source_label} model spectrum for overlay."
    transformed_x, transformed_y = transformed

    clipped_x: list[float] = []
    clipped_y: list[float] = []
    for wavelength, flux in zip(transformed_x, transformed_y):
        if not isinstance(wavelength, int | float) or not isinstance(flux, int | float):
            continue
        x_value = float(wavelength)
        y_value = float(flux)
        if not math.isfinite(x_value) or not math.isfinite(y_value):
            continue
        if x_value < observed_min or x_value > observed_max:
            continue
        clipped_x.append(x_value)
        clipped_y.append(y_value)

    if len(clipped_x) < 2 or len(clipped_y) < 2:
        return None, f"No transformed {source_label} points overlap the observed wavelength range."

    rmse_raw = model_entry.get("rmse")
    rmse = float(rmse_raw) if isinstance(rmse_raw, int | float) and math.isfinite(float(rmse_raw)) else None
    model_path = str(model_entry.get("model_path", ""))
    fin_name = str(model_entry.get("fin", ""))
    return (
        {
            "fit_source": fit_source,
            "mode": mode,
            "model_name": str(model_entry.get("model_name", "")),
            "model_path": model_path,
            "fin": fin_name,
            "rmse": rmse,
            "fit_params": fit_params,
            "x": clipped_x,
            "y": clipped_y,
            "observed_lambda_min": observed_min,
            "observed_lambda_max": observed_max,
        },
        None,
    )


def build_upload_grid_overlay_trace(
    *,
    config: dict[str, object],
    snapshot: dict[str, object],
    model_entry: dict[str, object],
    native: bool = False,
) -> tuple[dict[str, object] | None, str | None]:
    upload_token = str(snapshot.get("upload_token", "")).strip()
    if not is_valid_upload_token(upload_token):
        return None, "Grid search upload token is invalid."

    upload_root = upload_root_path(config)
    entries = {str(item.get("token", "")): item for item in list_upload_manifests(upload_root)}
    entry = entries.get(upload_token)
    if entry is None:
        return None, "Uploaded spectrum is no longer available."

    source_path = upload_source_path(upload_root, upload_token, entry)
    if source_path is None:
        return None, "Uploaded spectrum file is missing."

    lambda_min, lambda_max = spectrum_lambda_bounds(config)
    try:
        observed = load_upload(entry, source_path, lambda_min=lambda_min, lambda_max=lambda_max)
    except Exception as exc:
        return None, f"Could not parse uploaded spectrum: {exc}"
    observed_range = _observed_overlay_wavelength_bounds(observed)
    medium = str(observed.get("wavelength_medium", "air"))
    if "wavelength_medium" in snapshot and snapshot["wavelength_medium"] != medium:
        return None, "Upload wavelength convention changed; rerun the grid fit."
    if observed_range is None:
        return None, "Uploaded spectrum does not have enough valid wavelength points."
    observed_min, observed_max = observed_range

    mode = "both" if str(snapshot.get("mode", "")).strip().lower() == "both" else "normalized"
    fit_params_raw = model_entry.get("fit_params")
    if not isinstance(fit_params_raw, dict):
        return None, "Best-fit model is missing fit parameters."
    fit_params = normalize_transform_params(fit_params_raw)

    fit_source = normalize_grid_fit_source(model_entry.get("fit_source", GRID_FIT_SOURCE_CMFGEN))
    if fit_source in NPZ_GRID_FIT_SOURCES:
        return _build_tlusty_overlay_trace(
            config=config,
            model_entry=model_entry,
            mode=mode,
            fit_params=fit_params,
            observed_min=observed_min,
            observed_max=observed_max,
            wavelength_medium=medium,
            native=native,
        )

    model_relpath = str(model_entry.get("model_path", "")).strip()
    fin_name = str(model_entry.get("fin", "")).strip()
    if not model_relpath or not fin_name:
        return None, "Best-fit model entry is incomplete."

    basepath = str(config.get("basepath", "."))
    try:
        model_dir = resolve_path(basepath, model_relpath)
    except FileNotFoundError:
        return None, f"Best-fit model path '{model_relpath}' is not available."
    if not model_dir.is_dir():
        return None, f"Best-fit model path '{model_relpath}' is not available."

    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        return None, f"Final spectrum files are missing for model '{model_relpath}'."

    obs_dir = spectrum_files.get("obs_dir")
    obs_cont = spectrum_files.get("obs_cont")
    if not isinstance(obs_dir, Path) or not isinstance(obs_cont, Path):
        return None, f"Final spectrum paths are invalid for model '{model_relpath}'."
    fin_path = obs_dir / fin_name
    if not fin_path.is_file():
        return None, f"Final spectrum '{fin_name}' is missing for model '{model_relpath}'."

    try:
        continuum = load_obs_spectrum(
            obs_cont,
            lambda_min=lambda_min,
            lambda_max=lambda_max,
        )
        final = load_obs_spectrum(
            fin_path,
            lambda_min=lambda_min,
            lambda_max=lambda_max,
        )
    except Exception as exc:
        return None, f"Could not load model spectrum data: {exc}"

    model_series = build_final_model_series(continuum, final, mode=mode)
    if model_series is None:
        return None, "Could not prepare final model series for overlay."
    model_x, model_y = model_series

    if native:
        return {"frame": "model_vacuum", "model_path": model_relpath, "fit_params": fit_params,
                "rmse": model_entry.get("rmse"), "x": model_x, "y": model_y}, None

    transformed = apply_spectrum_transform(
        model_x,
        model_y,
        mode=mode,
        redshift=fit_params["redshift"],
        broadening_km_s=fit_params["broadening_km_s"],
        ebv=fit_params["ebv"],
        distance_kpc=fit_params["distance_kpc"],
        normalization=fit_params.get("normalization", 1.0),
        wavelength_medium=medium,
    )
    if transformed is None:
        return None, "Could not transform model spectrum for overlay."
    transformed_x, transformed_y = transformed

    clipped_x: list[float] = []
    clipped_y: list[float] = []
    for wavelength, flux in zip(transformed_x, transformed_y):
        if not isinstance(wavelength, int | float) or not isinstance(flux, int | float):
            continue
        x_value = float(wavelength)
        y_value = float(flux)
        if not math.isfinite(x_value) or not math.isfinite(y_value):
            continue
        if x_value < observed_min or x_value > observed_max:
            continue
        clipped_x.append(x_value)
        clipped_y.append(y_value)

    if len(clipped_x) < 2 or len(clipped_y) < 2:
        return None, "No transformed model points overlap the observed wavelength range."

    rmse_raw = model_entry.get("rmse")
    rmse = float(rmse_raw) if isinstance(rmse_raw, int | float) and math.isfinite(float(rmse_raw)) else None

    return (
        {
            "mode": mode,
            "model_name": str(model_entry.get("model_name", "")),
            "model_path": model_relpath,
            "fin": fin_name,
            "rmse": rmse,
            "fit_params": fit_params,
            "x": clipped_x,
            "y": clipped_y,
            "observed_lambda_min": observed_min,
            "observed_lambda_max": observed_max,
        },
        None,
    )
