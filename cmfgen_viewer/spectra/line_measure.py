"""Measure one spectral line between two wavelengths.

The continuum is 1 (a normalized spectrum) or a straight line through the
medians of the outer tenth of the range on each side. With r = F/F_c on the
samples inside the range (trapezoid weights):

- equivalent width W = ∫(1 − r) dλ, positive for absorption, in Å;
- centroid ∫λ(1 − r) dλ / ∫(1 − r) dλ, and the extremum of r;
- FWHM at half the extremum's depth (or height), interpolated;
- line flux ∫(F − F_c) dλ for absolute fluxes;
- optionally a Gaussian fit to 1 − r: centre, FWHM, depth and its W.

Errors on W come from the flux errors where given, otherwise from the
scatter of r in the edge samples; the continuum's own uncertainty is not
included. The centroid's velocity is given relative to the nearest
reference line inside the range, if any.
"""

from __future__ import annotations

import math

import numpy as np

from .constants import LIGHT_SPEED_KM_PER_S

CONTINUUM_MODES = ("auto", "unity", "linear")
EDGE_FRACTION = 0.1
FWHM_PER_SIGMA = 2*math.sqrt(2*math.log(2))


def _number(value) -> float | None:
    return float(value) if value is not None and np.isfinite(value) else None


def _trapezoid_weights(x) -> np.ndarray:
    weights = np.zeros_like(x)
    steps = np.diff(x)
    weights[:-1] += steps/2
    weights[1:] += steps/2
    return weights


def _crossing(x, depth, start: int, step: int, half: float) -> float | None:
    """Where *depth* falls below *half*, walking from *start* by *step*."""
    index = start
    while 0 <= index + step < len(x):
        nxt = index + step
        if depth[nxt] < half:
            fraction = (depth[index] - half)/(depth[index] - depth[nxt])
            return float(x[index] + fraction*(x[nxt] - x[index]))
        index = nxt
    return None


def _gaussian_fit(x, depth, errors, center, fwhm, sign) -> dict | None:
    from scipy.optimize import curve_fit

    def gaussian(values, amplitude, mean, sigma):
        return amplitude*np.exp(-0.5*((values - mean)/sigma)**2)

    span = float(x[-1] - x[0])
    step = float(np.median(np.diff(x)))
    sigma0 = (fwhm or span/3)/FWHM_PER_SIGMA
    amplitude0 = float(np.max(depth)) or 1e-3
    try:
        params, covariance = curve_fit(
            gaussian, x, depth, p0=(amplitude0, center, min(max(sigma0, step), span)),
            sigma=errors, absolute_sigma=errors is not None,
            bounds=([0, x[0], step/4], [np.inf, x[-1], 2*span]), maxfev=5000)
    except (RuntimeError, ValueError):
        return None
    amplitude, mean, sigma = params
    errors = np.sqrt(np.diag(covariance)) if np.all(np.isfinite(covariance)) else [np.nan]*3
    return {"center": float(mean), "center_err": _number(errors[1]), "fwhm": float(FWHM_PER_SIGMA*sigma),
            "depth": float(sign*amplitude), "ew": float(sign*amplitude*sigma*math.sqrt(2*math.pi))}


def nearest_line(lines, low: float, high: float, wavelength: float) -> dict | None:
    """The line (dict with wavelength) inside [low, high] nearest to *wavelength*."""
    inside = [line for line in lines if low <= line["wavelength"] <= high]
    return min(inside, key=lambda line: abs(line["wavelength"] - wavelength)) if inside else None


def measure_line(wavelength, flux, low: float, high: float, *, flux_err=None, flux_mode: str = "absolute",
                 continuum: str = "auto", gaussian: bool = True, lines=()) -> dict:
    """Measure the line between *low* and *high* (in *wavelength*'s units, Å).

    *continuum* "auto" means 1 for normalized fluxes and a line otherwise.
    *lines* are reference lines (label, wavelength) on the same axis.
    Raises ValueError for too few samples or a non-positive continuum.
    """
    if continuum not in CONTINUUM_MODES:
        raise ValueError(f"Unknown continuum: {continuum}")
    low, high = sorted((float(low), float(high)))
    wavelength = np.asarray(wavelength, dtype=float)
    flux = np.asarray(flux, dtype=float)
    errors = None if flux_err is None else np.asarray(flux_err, dtype=float)
    inside = (wavelength >= low) & (wavelength <= high) & np.isfinite(flux)
    x, y = wavelength[inside], flux[inside]
    if x.size < 5:
        raise ValueError("Select a range with at least five samples.")
    if continuum == "auto":
        continuum = "unity" if flux_mode == "normalized" else "linear"
    edge = (x <= low + EDGE_FRACTION*(high - low)) | (x >= high - EDGE_FRACTION*(high - low))
    if continuum == "unity":
        level, continuum_line = np.ones_like(x), None
    else:
        left = x <= low + EDGE_FRACTION*(high - low)
        right = x >= high - EDGE_FRACTION*(high - low)
        left = left if np.count_nonzero(left) >= 2 else np.arange(x.size) < 2
        right = right if np.count_nonzero(right) >= 2 else np.arange(x.size) >= x.size - 2
        x0, x1 = np.mean(x[left]), np.mean(x[right])
        y0, y1 = np.median(y[left]), np.median(y[right])
        level = y0 + (y1 - y0)*(x - x0)/(x1 - x0)
        continuum_line = [float(x0), float(y0), float(x1), float(y1)]
    if not np.all(level > 0):
        raise ValueError("The continuum is not positive across the range.")
    ratio = y/level
    weights = _trapezoid_weights(x)
    absorption = 1 - ratio
    ew = float(np.sum(weights*absorption))
    ratio_err = None
    if errors is not None and np.all(np.isfinite(errors[inside])) and np.all(errors[inside] > 0):
        ratio_err = errors[inside]/level
        ew_err = float(np.sqrt(np.sum((weights*ratio_err)**2)))
    elif np.count_nonzero(edge) >= 4:
        scatter = float(np.std(ratio[edge], ddof=1))
        ew_err = scatter*float(np.sqrt(np.sum(weights**2)))
    else:
        ew_err = None
    sign = 1.0 if ew >= 0 else -1.0
    depth = sign*absorption  # positive at the line, for either sign
    peak = int(np.argmax(depth))
    total = np.sum(weights*absorption)
    centroid = float(np.sum(weights*x*absorption)/total) if total else float(x[peak])
    half = depth[peak]/2
    left_half, right_half = _crossing(x, depth, peak, -1, half), _crossing(x, depth, peak, 1, half)
    fwhm = right_half - left_half if left_half is not None and right_half is not None else None
    line = nearest_line(lines, low, high, centroid)
    result = {
        "low": low, "high": high, "continuum": continuum, "continuum_line": continuum_line, "points": int(x.size),
        "ew": ew, "ew_err": _number(ew_err), "centroid": centroid,
        "extremum_wavelength": float(x[peak]), "extremum": float(ratio[peak]), "fwhm": _number(fwhm),
        "line_flux": float(np.sum(weights*(y - level))) if flux_mode == "absolute" else None,
        "line_label": line["label"] if line else None,
        "line_wavelength": float(line["wavelength"]) if line else None,
        "velocity": float(LIGHT_SPEED_KM_PER_S*(centroid/line["wavelength"] - 1)) if line else None,
        "gaussian": None,
    }
    if gaussian:
        result["gaussian"] = _gaussian_fit(x, depth, ratio_err, float(x[peak]), fwhm, sign)
        if result["gaussian"] and line:
            result["gaussian"]["velocity"] = float(LIGHT_SPEED_KM_PER_S*(result["gaussian"]["center"]
                                                                         / line["wavelength"] - 1))
    return result


def gaussian_profile(measurement: dict, points: int = 400):
    """The fitted Gaussian of a measurement as flux on the measured axis:
    (wavelength, flux, continuum) arrays across its range, or None without
    a fit (or, for a linear continuum, without its stored line)."""
    gauss = measurement.get("gaussian")
    line = measurement.get("continuum_line")
    if not gauss or (measurement.get("continuum") != "unity" and not line):
        return None
    x = np.linspace(measurement["low"], measurement["high"], points)
    if line:
        x0, y0, x1, y1 = line
        level = y0 + (y1 - y0)*(x - x0)/(x1 - x0)
    else:
        level = np.ones_like(x)
    sigma = gauss["fwhm"]/FWHM_PER_SIGMA
    ratio = 1 - gauss["depth"]*np.exp(-0.5*((x - gauss["center"])/sigma)**2)
    return x, level*ratio, level


CSV_COLUMNS = (("spectrum", "spectrum"), ("low", "low_A"), ("high", "high_A"), ("continuum", "continuum"),
               ("ew", "ew_A"), ("ew_err", "ew_err_A"), ("centroid", "centroid_A"), ("line_label", "line"),
               ("line_wavelength", "line_A"), ("velocity", "velocity_km_s"), ("fwhm", "fwhm_A"),
               ("extremum_wavelength", "extremum_A"), ("extremum", "extremum_rel"), ("line_flux", "line_flux"),
               ("gaussian.center", "gauss_center_A"), ("gaussian.fwhm", "gauss_fwhm_A"),
               ("gaussian.depth", "gauss_depth"), ("gaussian.ew", "gauss_ew_A"),
               ("gaussian.velocity", "gauss_velocity_km_s"), ("medium", "medium"))


def measurements_csv(rows, delimiter: str = ",") -> str:
    """Measurements (with "spectrum" and "medium" keys added) as CSV text."""
    import csv
    import io

    out = io.StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    writer.writerow(header for _, header in CSV_COLUMNS)
    for row in rows:
        values = []
        for key, _ in CSV_COLUMNS:
            value = row
            for part in key.split("."):
                value = value.get(part) if isinstance(value, dict) else None
            values.append("" if value is None else f"{value:.10g}" if isinstance(value, float) else value)
        writer.writerow(values)
    return out.getvalue()
