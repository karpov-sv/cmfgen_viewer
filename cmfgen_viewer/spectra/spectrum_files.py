"""Open one spectrum file for display, choosing the reader from its name.

CMFGEN observer-frame files (`obs_fin*`, `obs_cont`, `OBSFLUX`) hold Jy at
1 kpc on a vacuum axis; they are converted to F_λ per Å like the web viewer's
absolute mode. Other files go through the upload parser (FITS, VOTable, text),
which keeps their flux and their native wavelength medium.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .constants import JY_TO_FLAMBDA_ANGSTROM_FACTOR
from .wavelengths import normalize_wavelength_medium

# CMFGEN writes these without an extension; obs_fin.fits etc. are uploads.
CMFGEN_SPECTRUM_RE = re.compile(r"^(?:obs_fin[^.]*|obs_cont|OBSFLUX)$")


@dataclass(frozen=True)
class SpectrumFile:
    path: Path
    name: str
    kind: str  # "cmfgen", "observed" or "model" (a fitted grid model)
    wavelength: np.ndarray  # Å, ascending, in *medium*
    flux: np.ndarray  # F_λ per Å, or normalized
    medium: str
    flux_mode: str  # "absolute" or "normalized"
    warnings: tuple[str, ...] = ()
    format: str = ""  # reader's format name, e.g. "fits-table"
    flux_err: np.ndarray | None = None  # same units as flux; NaN where unknown


def is_cmfgen_spectrum(path: Path) -> bool:
    return bool(CMFGEN_SPECTRUM_RE.match(Path(path).name))


def default_medium(path: Path) -> str:
    """Models are vacuum; uploads default to air, as in the web viewer."""
    return "vacuum" if is_cmfgen_spectrum(path) else "air"


def display_name(path: Path) -> str:
    """CMFGEN files share names, so prefix the model folder."""
    path = Path(path)
    if not is_cmfgen_spectrum(path):
        return path.name
    model = path.parent.parent if path.parent.name == "obs" else path.parent
    return f"{model.name}/{path.name}"


def load_spectrum_file(path: Path | str, *, medium: str | None = None) -> SpectrumFile:
    """Read a spectrum; *medium* overrides the native wavelength convention."""
    path = Path(path).expanduser()
    if not path.is_file():
        raise ValueError(f"Not a file: {path}")
    medium = normalize_wavelength_medium(medium or default_medium(path))
    if is_cmfgen_spectrum(path):
        from .io import load_obs_spectrum

        data = load_obs_spectrum(path, as_arrays=True)
        wavelength = np.asarray(data["wavelength"], dtype=float)
        flux = np.asarray(data["flux"], dtype=float)*JY_TO_FLAMBDA_ANGSTROM_FACTOR/np.square(wavelength)
        kind, mode, warnings, format_name = "cmfgen", "absolute", (), "cmfgen-obs"
        flux_err = None
    else:
        from .observed_spectrum import parse_uploaded_spectrum

        data = parse_uploaded_spectrum(path, wavelength_medium=medium)
        if data.get("observation_type") == "photometry":
            raise ValueError(f"{path.name} is a photometry table, not a spectrum")
        wavelength = np.asarray(data["wavelength"], dtype=float)
        flux = np.asarray(data["flux"], dtype=float)
        kind, mode, warnings = "observed", str(data.get("flux_mode") or "absolute"), tuple(data.get("warnings") or ())
        format_name = str(data.get("format") or path.suffix.lstrip(".").lower())
        errors = data.get("flux_err")
        flux_err = (np.array([np.nan if v is None else v for v in errors], dtype=float)
                    if errors is not None and len(errors) == wavelength.size else None)
    keep = np.isfinite(wavelength) & (wavelength > 0)
    wavelength, flux = wavelength[keep], flux[keep]
    if wavelength.size < 2:
        raise ValueError(f"{path.name} has fewer than two valid points")
    order = np.argsort(wavelength, kind="stable")
    if flux_err is not None:
        flux_err = flux_err[keep][order]
    return SpectrumFile(path.resolve(), display_name(path), kind, wavelength[order], flux[order],
                        medium, mode, warnings, format_name, flux_err)
