"""Chi-square confidence profiles of grid-fit parameters, accumulated during a grid search."""

from __future__ import annotations

import math

from .grid_config import (
    GRID_FIT_SOURCE_POWR,
    TLUSTY_CHI2_CONFIDENCE_LEVELS,
    TLUSTY_CONFIDENCE_PARAM_SPECS,
    TLUSTY_CONFIDENCE_PHOTOMETRY_STRICT_REDUCED_CHI2_MAX,
)
from ..model.summary import parse_summary_float


def _parse_float_or_none(value: object) -> float | None:
    parsed = parse_summary_float(value)
    if parsed is None or not math.isfinite(parsed):
        return None
    return float(parsed)


def _parse_tlusty_profile_value(value: object, *, integer: bool) -> int | float | None:
    numeric = _parse_float_or_none(value)
    if numeric is None:
        return None
    if integer:
        return int(round(numeric))
    return float(numeric)


def empty_tlusty_confidence_profiles() -> dict[str, dict[int | float, dict[str, object]]]:
    profiles: dict[str, dict[int | float, dict[str, object]]] = {}
    for spec in TLUSTY_CONFIDENCE_PARAM_SPECS:
        profiles[str(spec["key"])] = {}
    return profiles


def _chi2_from_fit_item(item: dict[str, object]) -> float | None:
    chi2_raw = item.get("chi2")
    if isinstance(chi2_raw, int | float) and math.isfinite(float(chi2_raw)):
        chi2 = float(chi2_raw)
        if chi2 >= 0.0:
            return chi2

    rmse_raw = item.get("rmse")
    points_raw = item.get("points")
    if not isinstance(rmse_raw, int | float) or not math.isfinite(float(rmse_raw)):
        return None
    if not isinstance(points_raw, int | float):
        return None
    points = int(points_raw)
    if points <= 0:
        return None
    rmse = float(rmse_raw)
    return float(rmse * rmse * points)


def _fit_param_count_for_mode(mode: str) -> int:
    return 4 if str(mode).strip().lower() == "both" else 2


def update_tlusty_confidence_profiles(
    profiles: dict[str, dict[int | float, dict[str, object]]] | None,
    item: dict[str, object],
) -> None:
    if not isinstance(profiles, dict):
        return
    chi2 = _chi2_from_fit_item(item)
    if chi2 is None:
        return
    points_raw = item.get("points")
    points = int(points_raw) if isinstance(points_raw, int | float) else 0
    tlusty_params = item.get("grid_params", item.get("tlusty_params"))
    if not isinstance(tlusty_params, dict):
        return
    for spec in TLUSTY_CONFIDENCE_PARAM_SPECS:
        key = str(spec["key"])
        integer = bool(spec.get("integer", False))
        value = _parse_tlusty_profile_value(tlusty_params.get(key), integer=integer)
        if value is None:
            continue
        profile = profiles.get(key)
        if not isinstance(profile, dict):
            continue
        prev = profile.get(value)
        prev_chi2 = None
        if isinstance(prev, dict):
            prev_chi2_raw = prev.get("chi2")
            if isinstance(prev_chi2_raw, int | float) and math.isfinite(float(prev_chi2_raw)):
                prev_chi2 = float(prev_chi2_raw)
        if prev_chi2 is None or chi2 < prev_chi2:
            profile[value] = {"chi2": chi2, "points": points}


def summarize_tlusty_confidence_profiles(
    *,
    best_model: dict[str, object] | None,
    profiles: dict[str, dict[int | float, dict[str, object]]] | None,
    mode: str,
) -> dict[str, object]:
    if not isinstance(best_model, dict) or not isinstance(profiles, dict):
        return {}
    best_params = best_model.get("grid_params", best_model.get("tlusty_params"))
    if not isinstance(best_params, dict):
        return {}
    best_chi2 = _chi2_from_fit_item(best_model)
    if best_chi2 is None:
        return {}
    best_points_raw = best_model.get("points")
    best_points = int(best_points_raw) if isinstance(best_points_raw, int | float) and int(best_points_raw) > 0 else 0
    fit_param_count_raw = best_model.get("fit_param_count")
    fit_param_count = (
        int(fit_param_count_raw)
        if isinstance(fit_param_count_raw, int | float)
        and 0 <= int(fit_param_count_raw) < max(1, best_points)
        else _fit_param_count_for_mode(mode)
    )
    best_dof = max(1, best_points - fit_param_count)
    best_dof_eff_method_raw = best_model.get("dof_eff_method")
    best_dof_eff_method = str(best_dof_eff_method_raw).strip().lower()
    best_dof_eff_raw = best_model.get("dof_eff")
    if best_dof_eff_method == "nominal_photometry":
        best_dof_eff = best_dof
    else:
        best_dof_eff = int(best_dof_eff_raw) if isinstance(best_dof_eff_raw, int | float) and int(best_dof_eff_raw) > 0 else best_dof
    best_dof_eff = max(1, min(best_dof, best_dof_eff))
    best_reduced_chi2_eff = best_chi2 / max(1, best_dof_eff)

    chi2_weighting_raw = best_model.get("chi2_weighting")
    chi2_weighting = str(chi2_weighting_raw).strip().lower() if isinstance(chi2_weighting_raw, str) else ""
    photometry_error_weighting_raw = best_model.get("photometry_error_weighting")
    photometry_error_weighting = (
        str(photometry_error_weighting_raw).strip().lower()
        if isinstance(photometry_error_weighting_raw, str)
        else ""
    )
    photometry_known_errors_mode = (
        chi2_weighting == "photometry_flux_err_weighted"
        and photometry_error_weighting == "flux_err_or_2pct_fallback"
    )

    sigma2_hat_nominal = best_chi2 / max(1, best_dof)
    sigma2_hat = best_chi2 / max(1, best_dof_eff)
    if not math.isfinite(sigma2_hat) or sigma2_hat <= 0:
        sigma2_hat = sigma2_hat_nominal
    if not math.isfinite(sigma2_hat) or sigma2_hat <= 0:
        sigma2_hat = 1.0
    if not math.isfinite(sigma2_hat_nominal) or sigma2_hat_nominal <= 0:
        sigma2_hat_nominal = sigma2_hat

    confidence_method = "profile_delta_chi2_gaussian_unknown_variance"

    def confidence_score_from_chi2(chi2_value: float) -> float:
        return max(0.0, (chi2_value - best_chi2) / max(1e-12, sigma2_hat))

    if photometry_known_errors_mode:
        if best_reduced_chi2_eff <= TLUSTY_CONFIDENCE_PHOTOMETRY_STRICT_REDUCED_CHI2_MAX:
            confidence_method = "profile_delta_chi2_known_variance"
            sigma2_hat = 1.0
            sigma2_hat_nominal = 1.0

            def confidence_score_from_chi2(chi2_value: float) -> float:
                return max(0.0, chi2_value - best_chi2)

        else:
            confidence_method = "profile_delta_chi2_profile_jitter"

            def confidence_score_from_chi2(chi2_value: float) -> float:
                if chi2_value <= 0.0 or best_chi2 <= 0.0:
                    return math.inf
                return max(0.0, best_dof_eff * math.log(chi2_value / best_chi2))

    parameters: dict[str, object] = {}
    for spec in TLUSTY_CONFIDENCE_PARAM_SPECS:
        key = str(spec["key"])
        integer = bool(spec.get("integer", False))
        profile_raw = profiles.get(key)
        if not isinstance(profile_raw, dict) or not profile_raw:
            continue

        profile_min_by_value: dict[int | float, dict[str, object]] = {}
        for value_raw, payload in profile_raw.items():
            value = _parse_tlusty_profile_value(value_raw, integer=integer)
            if value is None:
                continue
            chi2 = None
            points = None
            if isinstance(payload, dict):
                chi2_raw = payload.get("chi2")
                if isinstance(chi2_raw, int | float) and math.isfinite(float(chi2_raw)):
                    chi2 = float(chi2_raw)
                points_raw = payload.get("points")
                if isinstance(points_raw, int | float):
                    points = int(points_raw)
            elif isinstance(payload, int | float) and math.isfinite(float(payload)):
                chi2 = float(payload)
            if chi2 is None:
                continue
            prev = profile_min_by_value.get(value)
            prev_chi2 = None
            if isinstance(prev, dict):
                prev_raw = prev.get("chi2")
                if isinstance(prev_raw, int | float) and math.isfinite(float(prev_raw)):
                    prev_chi2 = float(prev_raw)
            if prev_chi2 is None or chi2 < prev_chi2:
                profile_min_by_value[value] = {"chi2": chi2, "points": points}
        if not profile_min_by_value:
            continue

        sorted_profile = sorted(
            ((value, float(payload["chi2"]), payload.get("points")) for value, payload in profile_min_by_value.items()),
            key=lambda pair: float(pair[0]),
        )

        best_value = _parse_tlusty_profile_value(best_params.get(key), integer=integer)
        best_value_chi2 = None
        if best_value is not None:
            entry = profile_min_by_value.get(best_value)
            if isinstance(entry, dict):
                chi2_raw = entry.get("chi2")
                if isinstance(chi2_raw, int | float) and math.isfinite(float(chi2_raw)):
                    best_value_chi2 = float(chi2_raw)

        intervals: dict[str, object] = {}
        for level in TLUSTY_CHI2_CONFIDENCE_LEVELS:
            label = str(level.get("label", "")).strip()
            delta_limit_raw = level.get("delta_chi2")
            if not label or not isinstance(delta_limit_raw, int | float):
                continue
            delta_limit = float(delta_limit_raw)
            if not math.isfinite(delta_limit) or delta_limit < 0:
                continue
            allowed_values = [
                value
                for value, chi2, _points in sorted_profile
                if confidence_score_from_chi2(chi2) <= (delta_limit + 1e-12)
            ]
            if not allowed_values:
                continue
            intervals[label] = {
                "min_value": allowed_values[0],
                "max_value": allowed_values[-1],
                "count": len(allowed_values),
                "contains_best": bool(
                    best_value is not None and allowed_values[0] <= best_value <= allowed_values[-1]
                ),
            }
        if not intervals:
            continue

        parameters[key] = {
            "label": (
                "T*" if best_model.get("fit_source") == GRID_FIT_SOURCE_POWR and key == "teff_k"
                else str(spec.get("label", key))
            ),
            "unit": str(spec.get("unit", "")),
            "is_integer": integer,
            "samples": len(sorted_profile),
            "best_value": best_value,
            "best_value_chi2": float(best_value_chi2) if isinstance(best_value_chi2, int | float) else None,
            "intervals": intervals,
        }

    if not parameters:
        return {}
    assumptions = ""
    if confidence_method == "profile_delta_chi2_known_variance":
        assumptions = (
            "Gaussian residuals with known per-point photometric errors "
            "(uploaded flux_err or 2% flux fallback when missing). "
            "Confidence intervals use strict profile delta-chi2 likelihood-ratio thresholds."
        )
    elif confidence_method == "profile_delta_chi2_profile_jitter":
        assumptions = (
            "Gaussian residuals with known per-point photometric error shape but unknown global scatter scale. "
            "A profiled jitter scale is used (delta = dof_eff * ln(chi2/chi2_best)) "
            "to keep intervals robust under model misspecification."
        )
    else:
        assumptions = (
            "Gaussian residuals with unknown common variance; "
            "variance is estimated from the best-fit residual sum of squares. "
            "Effective degrees of freedom are estimated from residual autocorrelation "
            "using the initial positive sequence."
        )
    if confidence_method == "profile_delta_chi2_gaussian_unknown_variance" and best_dof_eff_method == "nominal_photometry":
        assumptions = (
            "Gaussian residuals with unknown common variance; "
            "variance is estimated from the best-fit residual sum of squares. "
            "For photometric uploads, effective degrees of freedom are set to nominal "
            "degrees of freedom (independent-band assumption)."
        )
    return {
        "method": confidence_method,
        "assumptions": assumptions,
        "chi2": {
            "best_chi2": best_chi2,
            "best_points": best_points,
            "fit_param_count": fit_param_count,
            "best_dof": best_dof,
            "best_dof_eff": best_dof_eff,
            "best_dof_eff_method": best_dof_eff_method,
            "reduced_chi2_eff": best_reduced_chi2_eff,
            "chi2_weighting": chi2_weighting,
            "photometry_error_weighting": photometry_error_weighting,
            "sigma2_hat": sigma2_hat,
            "sigma2_hat_nominal": sigma2_hat_nominal,
            "strict_reduced_chi2_threshold": TLUSTY_CONFIDENCE_PHOTOMETRY_STRICT_REDUCED_CHI2_MAX,
        },
        "levels": [
            {"label": str(item["label"]), "delta_chi2": float(item["delta_chi2"])}
            for item in TLUSTY_CHI2_CONFIDENCE_LEVELS
        ],
        "parameters": parameters,
    }
