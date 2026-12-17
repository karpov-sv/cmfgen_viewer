"""Continuum fitting and normalization of one spectrum.

The continuum is a smoothing function fitted to the samples inside the
continuum windows (all samples if there are none), minus the exclusions,
with iterative asymmetric sigma clipping: absorption lines fall below the
continuum and are rejected more readily than noise above it. Beyond the
outermost fitted samples the continuum is held constant instead of
extrapolated.

Settings are a plain dict, so a desktop session can store them:
``windows``/``exclusions`` hold ``[label,] min, max`` rows in the spectrum's
own file wavelengths, as the diagnostic regions do.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from .fit_regions import parse_fit_regions

METHODS = ("spline", "polynomial")
DEFAULT_SETTINGS = {"method": "spline", "knot_spacing": 0.0, "order": 3, "low_reject": 2.0,
                    "high_reject": 3.0, "iterations": 10, "windows": "", "exclusions": ""}
MAX_INTERVALS = 1000
MAX_KNOTS = 2000
MIN_SAMPLES = 10


def parse_intervals(text: str, name: str = "Windows") -> list[dict]:
    """Strictly parse ``[label,] min, max`` rows; overlaps are allowed."""
    rows = []
    for number, line in enumerate(str(text or "").splitlines(), 1):
        if not line.strip():
            continue
        try:
            rows.extend(parse_fit_regions(line)["windows"])
        except ValueError as exc:
            message = str(exc).removeprefix("Windows line 1: ")
            raise ValueError(f"{name} line {number}: {message}") from None
    if len(rows) > MAX_INTERVALS:
        raise ValueError(f"Use at most {MAX_INTERVALS} {name.lower()}.")
    return rows


def continuum_settings(values: dict | None) -> dict:
    """Checked settings with defaults filled in; raises ValueError."""
    values = dict(values or {})
    settings = {**DEFAULT_SETTINGS, **{key: values[key] for key in DEFAULT_SETTINGS if key in values}}
    if settings["method"] not in METHODS:
        raise ValueError(f"Unknown continuum method: {settings['method']}")
    try:
        for key in ("knot_spacing", "low_reject", "high_reject"):
            settings[key] = float(settings[key])
        for key in ("order", "iterations"):
            if float(settings[key]) != int(float(settings[key])):
                raise ValueError
            settings[key] = int(float(settings[key]))
    except (TypeError, ValueError):
        raise ValueError("Continuum settings must be numbers (order and iterations whole numbers).") from None
    if not (math.isfinite(settings["knot_spacing"]) and settings["knot_spacing"] >= 0):
        raise ValueError("Knot spacing must be zero (automatic) or positive.")
    if not 0 <= settings["order"] <= 30:
        raise ValueError("Polynomial order must be 0–30.")
    if not 0 <= settings["iterations"] <= 100:
        raise ValueError("Clipping iterations must be 0–100.")
    for key in ("low_reject", "high_reject"):
        if not (math.isfinite(settings[key]) and settings[key] > 0):
            raise ValueError("Rejection thresholds must be positive (in σ).")
    settings["windows"], settings["exclusions"] = str(settings["windows"]), str(settings["exclusions"])
    parse_intervals(settings["windows"], "Windows")
    parse_intervals(settings["exclusions"], "Exclusions")
    return settings


def interval_mask(wavelength, windows: list[dict], exclusions: list[dict]) -> np.ndarray:
    """Samples in any window (every sample if none) and in no exclusion."""
    wavelength = np.asarray(wavelength, dtype=float)
    mask = np.zeros(wavelength.shape, bool) if windows else np.ones(wavelength.shape, bool)
    for row in windows:
        mask |= (wavelength >= row["min"]) & (wavelength <= row["max"])
    for row in exclusions:
        mask &= ~((wavelength >= row["min"]) & (wavelength <= row["max"]))
    return mask


def auto_knot_spacing(x) -> float:
    """A twentieth of the fitted span."""
    return float(x[-1] - x[0])/20 if len(x) > 1 else 1.0


def _spline_knots(x, spacing: float) -> np.ndarray:
    """Interior knots about *spacing* apart, merged where an interval would
    hold fewer than five samples (empty gaps between windows included)."""
    count = min(int((x[-1] - x[0])/spacing), MAX_KNOTS)
    candidates = np.linspace(x[0], x[-1], count + 1)[1:-1] if count > 1 else np.array([])
    knots, start = [], x[0]
    for knot in candidates:
        if np.count_nonzero((x > start) & (x <= knot)) >= 5:
            knots.append(knot)
            start = knot
    # The last interval also needs samples; drop knots until it has them.
    while knots and np.count_nonzero(x > knots[-1]) < 5:
        knots.pop()
    return np.asarray(knots)


def _fit_function(x, y, settings: dict):
    """A callable continuum fitted to the ascending samples *x*, *y*."""
    if settings["method"] == "polynomial":
        order = min(settings["order"], len(x) - 1)
        return np.polynomial.Chebyshev.fit(x, y, order)
    from scipy.interpolate import LSQUnivariateSpline

    spacing = settings["knot_spacing"] or auto_knot_spacing(x)
    knots = _spline_knots(x, spacing)
    degree = min(3, len(x) - 1)
    return LSQUnivariateSpline(x, y, knots, k=degree)


def _robust_sigma(values) -> float:
    median = np.median(values)
    return float(1.4826*np.median(np.abs(values - median)))


def fit_continuum(wavelength, flux, settings: dict | None = None) -> dict:
    """Fit the continuum of one spectrum.

    Returns ``continuum`` (on every sample of *wavelength*), ``used`` (the
    samples of the final fit), ``candidates`` (inside the windows, before
    clipping) and ``iterations`` (clipping rounds run). Raises ValueError
    when too few samples are left.
    """
    settings = continuum_settings(settings)
    wavelength = np.asarray(wavelength, dtype=float)
    flux = np.asarray(flux, dtype=float)
    windows = parse_intervals(settings["windows"], "Windows")
    exclusions = parse_intervals(settings["exclusions"], "Exclusions")
    candidates = interval_mask(wavelength, windows, exclusions) & np.isfinite(wavelength) & np.isfinite(flux)
    if np.count_nonzero(candidates) < MIN_SAMPLES:
        raise ValueError(f"The continuum needs at least {MIN_SAMPLES} usable samples in its windows.")
    used = candidates.copy()
    rounds = 0
    while True:
        x, y = wavelength[used], flux[used]
        function = _fit_function(x, y, settings)
        if rounds >= settings["iterations"]:
            break
        residual = flux[candidates] - function(wavelength[candidates])
        sigma = _robust_sigma(residual[used[candidates]])
        if not sigma > 0:
            break
        keep = candidates.copy()
        keep[candidates] = (residual >= -settings["low_reject"]*sigma) & (residual <= settings["high_reject"]*sigma)
        rounds += 1
        if np.array_equal(keep, used) or np.count_nonzero(keep) < MIN_SAMPLES:
            break
        used = keep
    lo, hi = wavelength[used][0], wavelength[used][-1]
    continuum = np.asarray(function(np.clip(wavelength, lo, hi)), dtype=float)
    return {"continuum": continuum, "used": used, "candidates": candidates, "iterations": rounds}


def normalize_spectrum(spectrum, settings: dict | None = None):
    """*spectrum* (a SpectrumFile) divided by its fitted continuum.

    Flux errors are divided too; a non-positive continuum gives NaN.
    """
    continuum = fit_continuum(spectrum.wavelength, spectrum.flux, settings)["continuum"]
    with np.errstate(divide="ignore", invalid="ignore"):
        scale = np.where(continuum > 0, 1/continuum, np.nan)
    flux_err = None if spectrum.flux_err is None else spectrum.flux_err*scale
    return replace(spectrum, name=f"{spectrum.name} (normalized)", flux=spectrum.flux*scale,
                   flux_mode="normalized", flux_err=flux_err)
