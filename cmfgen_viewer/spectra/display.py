"""Display transforms for interactive spectrum comparison.

`DisplaySpectrum` applies broadening, redshift, reddening, scale and offset
to one spectrum. It caches each expensive stage, so dragging one control
repeats only the cheap ones. Broadening is applied in the rest frame:
velocity broadening commutes with redshift, and reddening is smooth enough
that applying it after broadening rather than before makes no visible
difference. `minmax_reduce` prepares a visible range for drawing.
"""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np

from .transforms import attenuation_from_exponent, gaussian_broaden_by_velocity, reddening_exponent
from .wavelengths import air_to_vacuum, normalize_wavelength_medium, vacuum_to_air


@dataclass
class DisplayTransform:
    redshift: float = 0.0
    ebv: float = 0.0
    r_v: float = 3.1
    broadening_km_s: float = 0.0  # Gaussian sigma
    log_scale: float = 0.0  # log10 of the flux factor
    offset: float = 0.0

    def validate(self) -> None:
        if not all(math.isfinite(v) for v in asdict(self).values()):
            raise ValueError("Transform values must be finite")
        if self.redshift <= -1 or self.r_v <= 0 or self.broadening_km_s < 0:
            raise ValueError("Require redshift > -1, R_V > 0 and broadening ≥ 0")

    @classmethod
    def from_dict(cls, values: dict) -> "DisplayTransform":
        known = {key: float(values[key]) for key in cls.__dataclass_fields__ if key in values}
        transform = cls(**known)
        transform.validate()
        return transform


class DisplaySpectrum:
    """One spectrum on a vacuum rest axis, with cached transform stages."""

    def __init__(self, wavelength, flux, medium: str = "vacuum"):
        wavelength = np.asarray(wavelength, dtype=float)
        self.flux = np.asarray(flux, dtype=float)
        if wavelength.shape != self.flux.shape or wavelength.ndim != 1 or np.any(np.diff(wavelength) < 0):
            raise ValueError("Expected matching one-dimensional arrays with ascending wavelength")
        medium = normalize_wavelength_medium(medium)
        self.vacuum = air_to_vacuum(wavelength) if medium == "air" else wavelength
        self._broadened = (0.0, self.flux)
        self._exponent = (None, None)
        self._axis = (None, None)

    def _reddened(self, transform: DisplayTransform) -> tuple[np.ndarray, np.ndarray]:
        """Observed vacuum wavelengths and the broadened, reddened flux."""
        if transform.broadening_km_s != self._broadened[0]:
            sigma = transform.broadening_km_s
            self._broadened = (sigma, gaussian_broaden_by_velocity(self.vacuum, self.flux, sigma)
                               if sigma > 0 else self.flux)
        y = self._broadened[1]
        observed = self.vacuum*(1 + transform.redshift)
        if transform.ebv:
            key = (transform.redshift, transform.r_v)
            if self._exponent[0] != key:
                self._exponent = (key, reddening_exponent(observed, r_v=transform.r_v))
            y = y*attenuation_from_exponent(self._exponent[1], transform.ebv)
        return observed, y

    @staticmethod
    def _median(y) -> float:
        finite = y[np.isfinite(y)]
        return float(np.median(finite)) if finite.size else 0.0

    def evaluate(self, transform: DisplayTransform, *, medium: str = "vacuum",
                 normalize: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """Observed-frame (x, y) on the *medium* axis, x ascending."""
        transform.validate()
        medium = normalize_wavelength_medium(medium)
        observed, y = self._reddened(transform)
        if normalize:
            median = self._median(y)
            y = y/median if median else y
        y = y*10**transform.log_scale + transform.offset
        if medium == "vacuum":
            return observed, y
        key = transform.redshift
        if self._axis[0] != key:
            axis = vacuum_to_air(observed)
            # The conventional 2000 Å cutoff leaves a tiny overlap; keep x ordered.
            order = np.argsort(axis, kind="stable") if np.any(np.diff(axis) < 0) else None
            self._axis = (key, (axis if order is None else axis[order], order))
        axis, order = self._axis[1]
        return axis, (y if order is None else y[order])


    def overlay(self, wavelength, flux, transform: DisplayTransform, *, source_medium: str = "vacuum",
                medium: str = "vacuum", normalize: bool = False) -> tuple[np.ndarray, np.ndarray]:
        """A curve on this spectrum's own axis (e.g. a fitted line profile), drawn
        as this spectrum is: the same shift, reddening, median division, scale
        and offset, but not broadened."""
        transform.validate()
        wavelength = np.asarray(wavelength, dtype=float)
        y = np.asarray(flux, dtype=float)
        vacuum = air_to_vacuum(wavelength) if normalize_wavelength_medium(source_medium) == "air" else wavelength
        observed = vacuum*(1 + transform.redshift)
        if transform.ebv:
            y = y*attenuation_from_exponent(reddening_exponent(observed, r_v=transform.r_v), transform.ebv)
        if normalize:
            median = self._median(self._reddened(transform)[1])
            y = y/median if median else y
        y = y*10**transform.log_scale + transform.offset
        x = observed if normalize_wavelength_medium(medium) == "vacuum" else vacuum_to_air(observed)
        return np.asarray(x, dtype=float), y


def minmax_reduce(x, y, xmin: float, xmax: float, bins: int = 2000) -> tuple[np.ndarray, np.ndarray]:
    """The visible range of ascending *x*, reduced to min/max pairs per bin.

    One point beyond each edge is kept so lines reach the plot border. Every
    point belongs to a bin, so the extremes of each bin survive, including
    the last partial bin. NaN gaps stay gaps.
    """
    x, y = np.asarray(x), np.asarray(y)
    lo = max(0, int(np.searchsorted(x, xmin)) - 1)
    hi = min(len(x), int(np.searchsorted(x, xmax, side="right")) + 1)
    x, y = x[lo:hi], y[lo:hi]
    n = len(x)
    if n <= 2*bins:
        return x, y
    width = -(-n//bins)
    rows = -(-n//width)
    pad = rows*width - n
    nan = np.isnan(y)
    low = np.concatenate([np.where(nan, np.inf, y), np.full(pad, np.inf)]).reshape(rows, width)
    high = np.concatenate([np.where(nan, -np.inf, y), np.full(pad, -np.inf)]).reshape(rows, width)
    start = np.arange(rows)*width
    imin, imax = start + low.argmin(axis=1), start + high.argmax(axis=1)
    index = np.column_stack([np.minimum(imin, imax), np.maximum(imin, imax)]).ravel()
    index = np.unique(np.concatenate([[0], np.minimum(index, n - 1), [n - 1]]))
    return x[index], y[index]
