"""Reference spectral lines and telluric bands shared with the web viewer.

The data file is also embedded in pages for static/spectral_lines.js, so both
front ends show the same markers. Rest wavelengths keep their native medium in
the file; callers get vacuum and air positions.
"""

from __future__ import annotations

import json
import math
import re
from functools import lru_cache

from ..core.locations import SPECTRAL_LINES_FILE
from .wavelengths import air_to_vacuum, normalize_wavelength_medium, vacuum_to_air


@lru_cache(maxsize=1)
def line_catalog() -> dict:
    """The raw catalog as stored, for embedding in pages."""
    data = json.loads(SPECTRAL_LINES_FILE.read_text(encoding="utf-8"))
    groups = data["groups"]
    for label, group, wavelength, medium in data["lines"]:
        if group not in groups or normalize_wavelength_medium(medium) != medium or not wavelength > 0:
            raise ValueError(f"Invalid spectral line entry: {label}")
    return data


# A wavelength (Fortran D exponents allowed), then an optional label after
# spaces, a comma or a semicolon; the same rule as parseCustomLines in
# static/spectral_lines.js.
_CUSTOM_LINE = re.compile(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eEdD][+-]?\d+)?)(?:[\s,;]+(.*))?$")


def parse_custom_lines(text: str, medium: str = "air") -> tuple[list[list], list[int]]:
    """Custom line rows in catalog form ([label, "custom", wavelength, medium])
    and the 1-based numbers of rows that are not a positive wavelength.

    Blank rows and `#` comments are skipped; a missing label becomes "λ Å".
    """
    medium = normalize_wavelength_medium(medium)
    lines, invalid = [], []
    for number, row in enumerate(str(text).splitlines(), start=1):
        row = row.strip()
        if not row or row.startswith("#"):
            continue
        match = _CUSTOM_LINE.match(row)
        wavelength = float(match.group(1).replace("d", "e").replace("D", "e")) if match else math.nan
        if not (math.isfinite(wavelength) and wavelength > 0):
            invalid.append(number)
            continue
        label = (match.group(2) or "").strip() or f"{wavelength:.15g} Å"
        lines.append([label, "custom", wavelength, medium])
    return lines, invalid


def reference_lines(medium: str = "vacuum", redshift: float = 0.0, custom=()) -> list[dict]:
    """Lines sorted by wavelength, redshifted in vacuum, then shown in *medium*.

    *custom* adds rows from `parse_custom_lines`.
    """
    medium = normalize_wavelength_medium(medium)
    rows = []
    for label, group, wavelength, native in [*line_catalog()["lines"], *custom]:
        vacuum = float(air_to_vacuum(wavelength)) if native == "air" else float(wavelength)
        shifted = vacuum*(1 + redshift)
        rows.append({"label": label, "group": group, "vacuum": vacuum,
                     "wavelength": shifted if medium == "vacuum" else float(vacuum_to_air(shifted))})
    return sorted(rows, key=lambda row: row["vacuum"])


def line_groups() -> dict[str, dict]:
    """Group name -> {"label", "color"}, in display order."""
    return dict(line_catalog()["groups"])


def telluric_bands(medium: str = "air") -> list[dict]:
    """Approximate telluric absorption intervals; stored in air."""
    medium = normalize_wavelength_medium(medium)
    rows = []
    for label, low, high in line_catalog()["telluric_bands"]:
        if medium == "vacuum":
            low, high = float(air_to_vacuum(low)), float(air_to_vacuum(high))
        rows.append({"label": label, "min": float(low), "max": float(high)})
    return rows
