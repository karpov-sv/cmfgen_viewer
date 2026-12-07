"""Numerical fitting and spectrum preparation for model-grid candidates."""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any

from .grid_catalog import _cmfgen_fit_params_payload, _tlusty_fit_params_payload
from .grid_config import (
    GRID_FIT_SOURCE_CMFGEN,
    GRID_FIT_SOURCE_TLUSTY,
    GRID_FIT_SOURCE_PHOENIX,
    NPZ_GRID_FIT_SOURCES,
    TLUSTY_FIT_MAX_MODEL_POINTS,
    _normalize_grid_fit_source,
)
from .parsers.common import downsample_xy
from .spectrum_constants import (
    FIT_CANCELED_MESSAGE,
    SPECTRUM_TRANSFORM_DEFAULTS,
)
from .spectrum_fitting import fit_model_to_observed
from .spectrum_io import discover_final_spectrum_files, load_obs_spectrum

try:
    import numpy as np
except ModuleNotFoundError:  # pragma: no cover - runtime dependency
    np = None  # type: ignore[assignment]


def _fit_bounds_payload(bounds: dict[str, tuple[float, float]]) -> dict[str, list[float]]:
    return {
        name: [float(min_value), float(max_value)]
        for name, (min_value, max_value) in bounds.items()
    }


def _fit_wavelength_range_payload(bounds: tuple[float, float] | None) -> dict[str, float]:
    if bounds is None:
        return {}
    return {"min": float(bounds[0]), "max": float(bounds[1])}


def _fit_wavelength_range_from_payload(payload: object) -> tuple[float, float] | None:
    if not isinstance(payload, dict):
        return None
    min_raw = payload.get("min")
    max_raw = payload.get("max")
    if not isinstance(min_raw, int | float) or not isinstance(max_raw, int | float):
        return None
    min_value = float(min_raw)
    max_value = float(max_raw)
    if not math.isfinite(min_value) or not math.isfinite(max_value):
        return None
    if min_value > max_value:
        min_value, max_value = max_value, min_value
    if min_value <= 0 or min_value >= max_value:
        return None
    return min_value, max_value


def _resolve_grid_fit_pool_size(max_pool_size: int, total_models: int) -> int:
    if total_models <= 1:
        return 1
    resolved = int(max_pool_size) if isinstance(max_pool_size, int | float) else 0
    if resolved <= 0:
        cpu_count = os.cpu_count()
        resolved = cpu_count if isinstance(cpu_count, int) and cpu_count > 0 else 1
    resolved = max(1, resolved)
    return min(int(total_models), resolved)


def _fit_single_cmfgen_candidate(
    *,
    candidate: dict[str, object],
    observed: dict[str, object],
    mode: str,
    fit_bounds: dict[str, tuple[float, float]],
    lambda_min: float,
    lambda_max: float,
    should_cancel: object | None = None,
) -> dict[str, object]:
    model_name = str(candidate.get("model_name", "")).strip()
    model_relpath = str(candidate.get("model_relpath", candidate.get("model_path", ""))).strip().strip("/")
    model_path_str = str(candidate.get("model_path_str", "")).strip()
    if not model_name or not model_relpath or not model_path_str:
        return {"status": "failed"}

    model_dir = Path(model_path_str)
    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        return {"status": "failed"}

    fin_files = spectrum_files.get("fin_files")
    if not isinstance(fin_files, list) or not fin_files:
        return {"status": "failed"}
    selected_fin = fin_files[0]
    if not isinstance(selected_fin, Path):
        return {"status": "failed"}

    try:
        continuum = {} if mode == "both" else load_obs_spectrum(
            Path(spectrum_files["obs_cont"]),
            lambda_min=lambda_min,
            lambda_max=lambda_max,
            as_arrays=True,
        )
        final = load_obs_spectrum(
            selected_fin,
            lambda_min=lambda_min,
            lambda_max=lambda_max,
            as_arrays=True,
        )
    except Exception:
        return {"status": "failed"}

    best_params, metrics, fit_error = fit_model_to_observed(
        continuum,
        final,
        observed,
        mode=mode,
        initial_params=SPECTRUM_TRANSFORM_DEFAULTS,
        bounds_override=fit_bounds,
        should_cancel=should_cancel,
    )
    if fit_error == FIT_CANCELED_MESSAGE:
        return {"status": "canceled"}
    if fit_error or best_params is None or not isinstance(metrics, dict):
        return {"status": "failed"}

    rmse_raw = metrics.get("rmse")
    if not isinstance(rmse_raw, int | float) or not math.isfinite(float(rmse_raw)):
        return {"status": "failed"}

    points_raw = metrics.get("points", 0)
    points = int(points_raw) if isinstance(points_raw, int | float) else 0
    chi2_raw = metrics.get("chi2")
    chi2_value = float(chi2_raw) if isinstance(chi2_raw, int | float) and math.isfinite(float(chi2_raw)) else None
    dof_raw = metrics.get("dof")
    dof_value = int(dof_raw) if isinstance(dof_raw, int | float) and int(dof_raw) > 0 else None
    dof_eff_raw = metrics.get("dof_eff")
    dof_eff_value = int(dof_eff_raw) if isinstance(dof_eff_raw, int | float) and int(dof_eff_raw) > 0 else None
    dof_eff_method_raw = metrics.get("dof_eff_method")
    dof_eff_method = str(dof_eff_method_raw).strip() if isinstance(dof_eff_method_raw, str) else ""
    fit_param_count_raw = metrics.get("fit_param_count")
    fit_param_count = (
        int(fit_param_count_raw)
        if isinstance(fit_param_count_raw, int | float) and int(fit_param_count_raw) >= 0
        else None
    )
    fixed_fit_params_raw = metrics.get("fixed_fit_params")
    fixed_fit_params = dict(fixed_fit_params_raw) if isinstance(fixed_fit_params_raw, dict) else {}
    chi2_weighting_raw = metrics.get("chi2_weighting")
    chi2_weighting = str(chi2_weighting_raw).strip() if isinstance(chi2_weighting_raw, str) else ""
    photometry_error_weighting_raw = metrics.get("photometry_error_weighting")
    photometry_error_weighting = (
        str(photometry_error_weighting_raw).strip()
        if isinstance(photometry_error_weighting_raw, str)
        else ""
    )
    photometry_flux_err_provided_raw = metrics.get("photometry_flux_err_provided_points")
    photometry_flux_err_provided = (
        int(photometry_flux_err_provided_raw)
        if isinstance(photometry_flux_err_provided_raw, int | float) and int(photometry_flux_err_provided_raw) >= 0
        else None
    )
    photometry_flux_err_fallback_raw = metrics.get("photometry_flux_err_fallback_points")
    photometry_flux_err_fallback = (
        int(photometry_flux_err_fallback_raw)
        if isinstance(photometry_flux_err_fallback_raw, int | float) and int(photometry_flux_err_fallback_raw) >= 0
        else None
    )
    flux_error_weighting_raw = metrics.get("flux_error_weighting")
    flux_error_weighting = (
        str(flux_error_weighting_raw).strip()
        if isinstance(flux_error_weighting_raw, str)
        else ""
    )
    spectrum_flux_err_provided_raw = metrics.get("spectrum_flux_err_provided_points")
    spectrum_flux_err_provided = (
        int(spectrum_flux_err_provided_raw)
        if isinstance(spectrum_flux_err_provided_raw, int | float) and int(spectrum_flux_err_provided_raw) >= 0
        else None
    )
    spectrum_flux_err_fallback_raw = metrics.get("spectrum_flux_err_fallback_points")
    spectrum_flux_err_fallback = (
        int(spectrum_flux_err_fallback_raw)
        if isinstance(spectrum_flux_err_fallback_raw, int | float) and int(spectrum_flux_err_fallback_raw) >= 0
        else None
    )
    cmfgen_params_raw = candidate.get("cmfgen_params")
    if isinstance(cmfgen_params_raw, dict):
        cmfgen_params = _cmfgen_fit_params_payload(cmfgen_params_raw)
    else:
        cmfgen_params = _cmfgen_fit_params_payload(candidate)
    return {
        "status": "success",
        "item": {
            "fit_source": GRID_FIT_SOURCE_CMFGEN,
            "model_name": model_name,
            "model_path": model_relpath,
            "fin": selected_fin.name,
            "rmse": float(rmse_raw),
            "points": points,
            "chi2": chi2_value,
            "dof": dof_value,
            "dof_eff": dof_eff_value,
            "dof_eff_method": dof_eff_method,
            "fit_param_count": fit_param_count,
            "fixed_fit_params": fixed_fit_params,
            "chi2_weighting": chi2_weighting,
            "fit_regions": metrics.get("fit_regions", {}),
            "window_scores": metrics.get("window_scores", []),
            "photometry_error_weighting": photometry_error_weighting,
            "photometry_flux_err_provided_points": photometry_flux_err_provided,
            "photometry_flux_err_fallback_points": photometry_flux_err_fallback,
            "flux_error_weighting": flux_error_weighting,
            "spectrum_flux_err_provided_points": spectrum_flux_err_provided,
            "spectrum_flux_err_fallback_points": spectrum_flux_err_fallback,
            "cmfgen_params": cmfgen_params,
            "fit_params": {
                "redshift": float(best_params.get("redshift", 0.0)),
                "broadening_km_s": float(best_params.get("broadening_km_s", 0.0)),
                "ebv": float(best_params.get("ebv", 0.0)),
                "distance_kpc": float(best_params.get("distance_kpc", 1.0)),
            },
        },
    }


_GRID_FIT_WORKER_CONTEXT: dict[str, object] = {}


def _load_tlusty_npz_arrays(npz_path: Path) -> dict[str, object] | None:
    if np is None:
        return None
    if not npz_path.is_file():
        return None
    try:
        from .grid_storage import load_spectrum

        keys = (
            "wavelength_angstrom", "flux_lambda_cgs", "hnu_cgs", "y_col_1",
            "continuum_lambda_cgs", "normalized_flux_candidate", "normalized_wavelength_angstrom", "x_axis_kind", "wavelength_medium",
        )
        stored = load_spectrum(npz_path, keys=keys)
        from .wavelengths import air_to_vacuum, imported_model_wavelength_medium, vacuum_to_air

        arrays = {key: np.asarray(value, dtype=np.float64).reshape(-1)
                  for key, value in stored.items() if key not in {"x_axis_kind", "wavelength_medium"}}
        if imported_model_wavelength_medium(stored, filename=npz_path.name) == "air":
            vacuum = air_to_vacuum(arrays["wavelength_angstrom"])
            arrays["wavelength_angstrom"] = vacuum
            # F_lambda transforms inversely to the wavelength differential.
            # Dimensionless normalized profiles keep their original values.
            jacobian = vacuum_to_air(vacuum, flux_jacobian=True)
            for key in ("flux_lambda_cgs", "hnu_cgs", "y_col_1", "continuum_lambda_cgs"):
                if key in arrays:
                    arrays[key] = arrays[key] / jacobian
        return arrays
    except Exception:
        return None


def _tlusty_pick_flux_array(arrays: dict[str, object]) -> object | None:
    preferred = ["flux_lambda_cgs", "hnu_cgs", "y_col_1"]
    for name in preferred:
        value = arrays.get(name)
        if value is not None:
            return value
    return None


def _build_tlusty_model_series(
    *,
    mode: str,
    spectrum_path: Path,
    continuum_path: Path | None,
    max_points: int = 0,
    as_arrays: bool = False,
) -> tuple[Any, Any, str | None]:
    if np is None:
        return None, None, "numpy is required for TLUSTY fitting."

    spectrum_arrays = _load_tlusty_npz_arrays(spectrum_path)
    if not isinstance(spectrum_arrays, dict):
        return None, None, f"TLUSTY spectrum file is not available: {spectrum_path.name}"

    if mode != "both" and "normalized_wavelength_angstrom" in spectrum_arrays:
        spectrum_arrays = dict(spectrum_arrays)
        spectrum_arrays["wavelength_angstrom"] = spectrum_arrays["normalized_wavelength_angstrom"]
        spectrum_arrays["flux_lambda_cgs"] = spectrum_arrays["normalized_flux_candidate"]
    wavelength_raw = spectrum_arrays.get("wavelength_angstrom")
    flux_raw = _tlusty_pick_flux_array(spectrum_arrays)
    if wavelength_raw is None or flux_raw is None:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' is missing required arrays."

    wavelength = np.asarray(wavelength_raw, dtype=np.float64).reshape(-1)
    flux = np.asarray(flux_raw, dtype=np.float64).reshape(-1)
    if wavelength.size != flux.size or wavelength.size < 2:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' has incompatible wavelength/flux arrays."

    y_values: object
    if mode == "both":
        y_values = flux
    else:
        normalized_candidate = spectrum_arrays.get("normalized_flux_candidate")
        if normalized_candidate is not None:
            y_values = np.asarray(normalized_candidate, dtype=np.float64).reshape(-1)
            if y_values.size != wavelength.size:
                normalized_candidate = None
        if normalized_candidate is None:
            continuum = spectrum_arrays.get("continuum_lambda_cgs")
            if continuum is not None:
                continuum_arr = np.asarray(continuum, dtype=np.float64).reshape(-1)
                if continuum_arr.size != wavelength.size:
                    continuum_arr = np.array([], dtype=np.float64)
            else:
                continuum_arr = np.array([], dtype=np.float64)

            if continuum_arr.size != wavelength.size and continuum_path is not None:
                continuum_arrays = _load_tlusty_npz_arrays(continuum_path)
                if not isinstance(continuum_arrays, dict):
                    return None, None, f"TLUSTY continuum file is not available: {continuum_path.name}"
                continuum_wavelength_raw = continuum_arrays.get("wavelength_angstrom")
                continuum_flux_raw = continuum_arrays.get("continuum_lambda_cgs")
                if continuum_flux_raw is None:
                    continuum_flux_raw = _tlusty_pick_flux_array(continuum_arrays)
                if continuum_wavelength_raw is None or continuum_flux_raw is None:
                    return None, None, f"TLUSTY continuum file '{continuum_path.name}' is missing required arrays."

                continuum_wavelength = np.asarray(continuum_wavelength_raw, dtype=np.float64).reshape(-1)
                continuum_flux = np.asarray(continuum_flux_raw, dtype=np.float64).reshape(-1)
                if continuum_wavelength.size != continuum_flux.size or continuum_wavelength.size < 2:
                    return None, None, f"TLUSTY continuum file '{continuum_path.name}' has incompatible arrays."

                cont_valid = np.isfinite(continuum_wavelength) & np.isfinite(continuum_flux) & (continuum_wavelength > 0)
                continuum_wavelength = continuum_wavelength[cont_valid]
                continuum_flux = continuum_flux[cont_valid]
                if continuum_wavelength.size < 2:
                    return None, None, f"TLUSTY continuum file '{continuum_path.name}' has too few valid points."

                order = np.argsort(continuum_wavelength)
                continuum_wavelength = continuum_wavelength[order]
                continuum_flux = continuum_flux[order]
                unique = np.concatenate(([True], np.diff(continuum_wavelength) > 0.0))
                continuum_wavelength = continuum_wavelength[unique]
                continuum_flux = continuum_flux[unique]
                if continuum_wavelength.size < 2:
                    return None, None, f"TLUSTY continuum file '{continuum_path.name}' has duplicate wavelength points only."
                continuum_arr = np.interp(wavelength, continuum_wavelength, continuum_flux, left=np.nan, right=np.nan)

            if continuum_arr.size != wavelength.size:
                return None, None, "Could not derive continuum for normalized TLUSTY fitting."

            with np.errstate(divide="ignore", invalid="ignore"):
                y_values = flux / continuum_arr

    y_array = np.asarray(y_values, dtype=np.float64).reshape(-1)
    if y_array.size != wavelength.size:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' has inconsistent vectors."

    valid = np.isfinite(wavelength) & np.isfinite(y_array) & (wavelength > 0)
    wavelength = wavelength[valid]
    y_array = y_array[valid]
    if wavelength.size < 2:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' has too few valid points."

    order = np.argsort(wavelength)
    wavelength = wavelength[order]
    y_array = y_array[order]
    unique = np.concatenate(([True], np.diff(wavelength) > 0.0))
    wavelength = wavelength[unique]
    y_array = y_array[unique]
    if wavelength.size < 2:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' has duplicate wavelengths only."

    if as_arrays and (max_points <= 0 or len(wavelength) <= max_points):
        return wavelength, y_array, None
    x_values = wavelength.tolist()
    y_values_out = y_array.tolist()
    if max_points > 0 and len(x_values) > max_points:
        x_values, y_values_out = downsample_xy(x_values, y_values_out, max_points=max_points)
    if len(x_values) < 2:
        return None, None, f"TLUSTY spectrum file '{spectrum_path.name}' has too few usable points."
    if as_arrays:
        return np.asarray(x_values), np.asarray(y_values_out), None
    return x_values, y_values_out, None


def _fit_single_tlusty_candidate(
    *,
    candidate: dict[str, object],
    observed: dict[str, object],
    mode: str,
    fit_bounds: dict[str, tuple[float, float]],
    should_cancel: object | None = None,
    fit_source: str = GRID_FIT_SOURCE_TLUSTY,
) -> dict[str, object]:
    """Fit a shared NPZ grid; retain the historical helper name for compatibility."""
    if fit_source == GRID_FIT_SOURCE_PHOENIX and mode != "both":
        return {"status": "failed"}
    model_name = str(candidate.get("model_name", "")).strip()
    model_path = str(candidate.get("model_path", "")).strip()
    spectrum_relpath = str(candidate.get("spectrum_relpath", "")).strip()
    spectrum_path_str = str(candidate.get("spectrum_path_str", "")).strip()
    continuum_relpath = str(candidate.get("continuum_relpath", "")).strip()
    continuum_path_str = str(candidate.get("continuum_path_str", "")).strip()
    fin_label = str(candidate.get("spectrum_label", "spectrum")).strip() or "spectrum"
    if not model_name or not model_path or not spectrum_path_str:
        return {"status": "failed"}

    spectrum_path = Path(spectrum_path_str)
    continuum_path = Path(continuum_path_str) if continuum_path_str else None
    # Deliberately sampled caches and band-integrated photometry must retain
    # line areas. Index-based thinning can discard sparsely sampled IR points.
    metadata = candidate.get("grid_metadata") or {}
    controlled_sampling = metadata.get("resolving_power") or metadata.get("sed_binning_power")
    photometry = str(observed.get("observation_type", "")).lower() == "photometry"
    point_limit = (
        TLUSTY_FIT_MAX_MODEL_POINTS
        if fit_source == GRID_FIT_SOURCE_TLUSTY and not controlled_sampling and not photometry else 0
    )
    model_x, model_y, build_error = _build_tlusty_model_series(
        mode=mode,
        spectrum_path=spectrum_path,
        continuum_path=continuum_path,
        max_points=point_limit,
        as_arrays=True,
    )
    if build_error or model_x is None or model_y is None:
        return {"status": "failed"}
    model_x, model_y = np.asarray(model_x), np.asarray(model_y)
    if fit_source == GRID_FIT_SOURCE_PHOENIX and np.any(model_y < 0):
        return {"status": "failed"}

    tlusty_params_raw = candidate.get("grid_params", candidate.get("tlusty_params"))
    if isinstance(tlusty_params_raw, dict):
        tlusty_params = _tlusty_fit_params_payload(tlusty_params_raw)
    else:
        tlusty_params = _tlusty_fit_params_payload(candidate)

    best_params, metrics, fit_error = fit_model_to_observed(
        {},
        {},
        observed,
        mode=mode,
        initial_params=SPECTRUM_TRANSFORM_DEFAULTS,
        bounds_override=fit_bounds,
        should_cancel=should_cancel,
        absolute_scale_mode="free",
        prepared_model=(model_x, model_y),
    )
    if fit_error == FIT_CANCELED_MESSAGE:
        return {"status": "canceled"}
    if fit_error or best_params is None or not isinstance(metrics, dict):
        return {"status": "failed"}

    rmse_raw = metrics.get("rmse")
    if not isinstance(rmse_raw, int | float) or not math.isfinite(float(rmse_raw)):
        return {"status": "failed"}
    points_raw = metrics.get("points", 0)
    points = int(points_raw) if isinstance(points_raw, int | float) else 0
    chi2_raw = metrics.get("chi2")
    chi2_value = float(chi2_raw) if isinstance(chi2_raw, int | float) and math.isfinite(float(chi2_raw)) else None
    dof_raw = metrics.get("dof")
    dof_value = int(dof_raw) if isinstance(dof_raw, int | float) and int(dof_raw) > 0 else None
    dof_eff_raw = metrics.get("dof_eff")
    dof_eff_value = int(dof_eff_raw) if isinstance(dof_eff_raw, int | float) and int(dof_eff_raw) > 0 else None
    dof_eff_method_raw = metrics.get("dof_eff_method")
    dof_eff_method = str(dof_eff_method_raw).strip() if isinstance(dof_eff_method_raw, str) else ""
    fit_param_count_raw = metrics.get("fit_param_count")
    fit_param_count = (
        int(fit_param_count_raw)
        if isinstance(fit_param_count_raw, int | float) and int(fit_param_count_raw) >= 0
        else None
    )
    fixed_fit_params_raw = metrics.get("fixed_fit_params")
    fixed_fit_params = dict(fixed_fit_params_raw) if isinstance(fixed_fit_params_raw, dict) else {}
    chi2_weighting_raw = metrics.get("chi2_weighting")
    chi2_weighting = str(chi2_weighting_raw).strip() if isinstance(chi2_weighting_raw, str) else ""
    photometry_error_weighting_raw = metrics.get("photometry_error_weighting")
    photometry_error_weighting = (
        str(photometry_error_weighting_raw).strip()
        if isinstance(photometry_error_weighting_raw, str)
        else ""
    )
    photometry_flux_err_provided_raw = metrics.get("photometry_flux_err_provided_points")
    photometry_flux_err_provided = (
        int(photometry_flux_err_provided_raw)
        if isinstance(photometry_flux_err_provided_raw, int | float) and int(photometry_flux_err_provided_raw) >= 0
        else None
    )
    photometry_flux_err_fallback_raw = metrics.get("photometry_flux_err_fallback_points")
    photometry_flux_err_fallback = (
        int(photometry_flux_err_fallback_raw)
        if isinstance(photometry_flux_err_fallback_raw, int | float) and int(photometry_flux_err_fallback_raw) >= 0
        else None
    )
    flux_error_weighting_raw = metrics.get("flux_error_weighting")
    flux_error_weighting = (
        str(flux_error_weighting_raw).strip()
        if isinstance(flux_error_weighting_raw, str)
        else ""
    )
    spectrum_flux_err_provided_raw = metrics.get("spectrum_flux_err_provided_points")
    spectrum_flux_err_provided = (
        int(spectrum_flux_err_provided_raw)
        if isinstance(spectrum_flux_err_provided_raw, int | float) and int(spectrum_flux_err_provided_raw) >= 0
        else None
    )
    spectrum_flux_err_fallback_raw = metrics.get("spectrum_flux_err_fallback_points")
    spectrum_flux_err_fallback = (
        int(spectrum_flux_err_fallback_raw)
        if isinstance(spectrum_flux_err_fallback_raw, int | float) and int(spectrum_flux_err_fallback_raw) >= 0
        else None
    )

    return {
        "status": "success",
        "item": {
            "fit_source": fit_source,
            "model_name": model_name,
            "model_path": model_path,
            "fin": fin_label,
            "rmse": float(rmse_raw),
            "points": points,
            "chi2": chi2_value,
            "dof": dof_value,
            "dof_eff": dof_eff_value,
            "dof_eff_method": dof_eff_method,
            "fit_param_count": fit_param_count,
            "fixed_fit_params": fixed_fit_params,
            "chi2_weighting": chi2_weighting,
            "fit_regions": metrics.get("fit_regions", {}),
            "window_scores": metrics.get("window_scores", []),
            "photometry_error_weighting": photometry_error_weighting,
            "photometry_flux_err_provided_points": photometry_flux_err_provided,
            "photometry_flux_err_fallback_points": photometry_flux_err_fallback,
            "flux_error_weighting": flux_error_weighting,
            "spectrum_flux_err_provided_points": spectrum_flux_err_provided,
            "spectrum_flux_err_fallback_points": spectrum_flux_err_fallback,
            "fit_params": {
                "redshift": float(best_params.get("redshift", 0.0)),
                "broadening_km_s": float(best_params.get("broadening_km_s", 0.0)),
                "ebv": float(best_params.get("ebv", 0.0)),
                "distance_kpc": 1.0,
                "normalization": float(best_params.get("normalization", 1.0)),
            },
            "spectrum_relpath": spectrum_relpath,
            "continuum_relpath": continuum_relpath,
            "grid_params": tlusty_params,
            "grid_metadata": dict(candidate.get("grid_metadata") or {}),
            **({
                "tlusty_spectrum_relpath": spectrum_relpath,
                "tlusty_continuum_relpath": continuum_relpath,
                "tlusty_grid": str(candidate.get("grid", "")),
                "tlusty_params": tlusty_params,
            } if fit_source == GRID_FIT_SOURCE_TLUSTY else {}),
        },
    }


def _fit_single_grid_candidate(
    *,
    fit_source: str,
    candidate: dict[str, object],
    observed: dict[str, object],
    mode: str,
    fit_bounds: dict[str, tuple[float, float]],
    lambda_min: float,
    lambda_max: float,
    should_cancel: object | None = None,
) -> dict[str, object]:
    if _normalize_grid_fit_source(fit_source) in NPZ_GRID_FIT_SOURCES:
        return _fit_single_tlusty_candidate(
            candidate=candidate,
            observed=observed,
            mode=mode,
            fit_bounds=fit_bounds,
            should_cancel=should_cancel,
            fit_source=_normalize_grid_fit_source(fit_source),
        )
    return _fit_single_cmfgen_candidate(
        candidate=candidate,
        observed=observed,
        mode=mode,
        fit_bounds=fit_bounds,
        lambda_min=lambda_min,
        lambda_max=lambda_max,
        should_cancel=should_cancel,
    )


def _grid_fit_worker_init(
    observed: dict[str, object],
    mode: str,
    fit_bounds: dict[str, tuple[float, float]],
    lambda_min: float,
    lambda_max: float,
    fit_source: str,
) -> None:
    global _GRID_FIT_WORKER_CONTEXT
    _GRID_FIT_WORKER_CONTEXT = {
        "observed": observed,
        "mode": mode,
        "fit_bounds": fit_bounds,
        "lambda_min": float(lambda_min),
        "lambda_max": float(lambda_max),
        "fit_source": _normalize_grid_fit_source(fit_source),
    }


def _grid_fit_worker_task(model_candidate: dict[str, object]) -> dict[str, object]:
    observed = _GRID_FIT_WORKER_CONTEXT.get("observed")
    mode = _GRID_FIT_WORKER_CONTEXT.get("mode")
    fit_bounds = _GRID_FIT_WORKER_CONTEXT.get("fit_bounds")
    lambda_min = _GRID_FIT_WORKER_CONTEXT.get("lambda_min")
    lambda_max = _GRID_FIT_WORKER_CONTEXT.get("lambda_max")
    fit_source = _GRID_FIT_WORKER_CONTEXT.get("fit_source")
    if not isinstance(observed, dict):
        return {"status": "failed"}
    if not isinstance(mode, str):
        return {"status": "failed"}
    if not isinstance(fit_bounds, dict):
        return {"status": "failed"}
    if not isinstance(lambda_min, int | float) or not isinstance(lambda_max, int | float):
        return {"status": "failed"}
    if not isinstance(model_candidate, dict):
        return {"status": "failed"}
    if not isinstance(fit_source, str):
        return {"status": "failed"}
    return _fit_single_grid_candidate(
        fit_source=fit_source,
        candidate=model_candidate,
        observed=observed,
        mode=mode,
        fit_bounds=fit_bounds,
        lambda_min=float(lambda_min),
        lambda_max=float(lambda_max),
        should_cancel=None,
    )
