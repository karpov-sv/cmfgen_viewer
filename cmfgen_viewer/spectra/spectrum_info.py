"""Describe a loaded spectrum file: type, points, range, sampling and headers.

Values describe the file as read, before any display transform. Sampling
resolution λ/Δλ comes from the pixel spacing and is always available; an
instrumental resolving power is reported only when a FITS header states it.
"""

from __future__ import annotations

import re
from pathlib import Path

import numpy as np

from .observed_spectrum import SUPPORTED_FITS_SUFFIXES
from .spectrum_files import SpectrumFile

# Header keywords for the instrumental resolving power, in order of preference.
# SPEC_RES is the ESO/IVOA standard; the others appear in archive products.
RESOLUTION_KEYWORDS = ("SPEC_RES", "SPECRES", "RESPOWER", "RESOLUTN", "RESOLUTION")

_FORMATS = {
    "cmfgen-obs": "CMFGEN observer-frame spectrum",
    "fits-image": "FITS image (wavelength from the header)",
    "fits-table": "FITS table",
    "votable": "VOTable",
    "text-table": "Text table",
    "csv-table": "CSV table",
}


def is_fits(path: Path) -> bool:
    return Path(path).suffix.lower() in SUPPORTED_FITS_SUFFIXES


def fits_headers(path: Path) -> list[tuple[str, str]]:
    """(label, header text) for every HDU, one card per line."""
    from astropy.io import fits

    headers = []
    with fits.open(path, memmap=False) as hdul:
        for index, hdu in enumerate(hdul):
            label = f"HDU {index}" + (f" {hdu.name}" if hdu.name and hdu.name != "PRIMARY" else "")
            text = hdu.header.tostring(sep="\n", endcard=False, padding=False)
            headers.append((label, "\n".join(line.rstrip() for line in text.splitlines())))
    return headers


_COMMENTARY_CARD = re.compile(r"^(HISTORY|COMMENT|END)\b(.*)$")
# A quoted string may hold '' (an escaped quote) and slashes; other values run
# up to the comment slash. CONTINUE cards carry the rest of a long string.
_VALUE_CARD = re.compile(r"^(?P<key>[^=]+?)(?P<pad>\s*)(?P<eq>=)(?P<lead>\s*)(?P<value>'(?:[^']|'')*'|[^/]*?)"
                         r"(?P<space>\s*)(?P<comment>/.*)?$")
_CONTINUE_CARD = re.compile(r"^(?P<key>CONTINUE)(?P<lead>\s+)(?P<value>'(?:[^']|'')*')(?P<space>\s*)(?P<comment>/.*)?$")


def header_card_parts(line: str) -> list[tuple[str, str]]:
    """Split one header card into (text, kind) pieces that join back to *line*.

    Kinds: keyword, equals, string, value, comment, commentary and plain.
    """
    if match := _COMMENTARY_CARD.match(line):
        return [(match[1], "keyword"), (match[2], "commentary")]
    match = _VALUE_CARD.match(line) or _CONTINUE_CARD.match(line)
    if not match:
        return [(line, "plain")]
    groups = match.groupdict()
    value = groups["value"]
    parts = [(groups["key"], "keyword"), (groups.get("pad") or "", "plain"), (groups.get("eq") or "", "equals"),
             (groups["lead"], "plain"), (value, "string" if value.startswith("'") else "value"),
             (groups["space"], "plain"), (groups["comment"] or "", "comment")]
    return [(text, kind) for text, kind in parts if text]


def header_resolution(path: Path) -> tuple[str, float] | None:
    """(keyword, value) of the first positive resolving power found in any HDU."""
    from astropy.io import fits

    with fits.open(path, memmap=False) as hdul:
        for keyword in RESOLUTION_KEYWORDS:
            for hdu in hdul:
                value = hdu.header.get(keyword)
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    return keyword, float(value)
    return None


def _number(value: float) -> str:
    return f"{value:,.6g}" if abs(value) < 1e6 else f"{value:.4g}"


def spectrum_summary(spectrum: SpectrumFile) -> list[tuple[str, str]]:
    """Labelled rows for display."""
    wave, flux = spectrum.wavelength, spectrum.flux
    rows = [("Name", spectrum.name), ("File", str(spectrum.path))]
    kind = "Model" if spectrum.kind == "cmfgen" else "Observed"
    rows.append(("Type", f"{kind}: {_FORMATS.get(spectrum.format, spectrum.format or 'unknown format')}"))
    try:
        rows.append(("File size", f"{spectrum.path.stat().st_size/1024:,.1f} KiB"))
    except OSError:
        pass
    rows.append(("Wavelengths in file", spectrum.medium))
    if spectrum.kind == "cmfgen":
        flux_text = "F_λ (erg s⁻¹ cm⁻² Å⁻¹) at 1 kpc, converted from Jy"
    elif spectrum.flux_mode == "normalized":
        flux_text = "Normalized (detected from the values)"
    else:
        flux_text = "As in the file, shown as F_λ"
    rows.append(("Flux", flux_text))
    rows.append(("Points", f"{wave.size:,}"))
    rows.append(("Wavelength range", f"{_number(wave[0])} – {_number(wave[-1])} Å"))
    step = np.diff(wave)
    positive = step > 0
    if np.any(positive):
        step, centre = step[positive], 0.5*(wave[1:] + wave[:-1])[positive]
        power = centre/step
        rows.append(("Sampling Δλ", f"median {_number(np.median(step))} Å "
                                    f"(range {_number(step.min())} – {_number(step.max())} Å)"))
        low, high = np.percentile(power, [5, 95])
        rows.append(("Sampling λ/Δλ", f"median {_number(np.median(power))} "
                                      f"(5–95%: {_number(low)} – {_number(high)})"))
    if is_fits(spectrum.path):
        try:
            found = header_resolution(spectrum.path)
        except (OSError, ValueError) as exc:
            found, rows = None, rows + [("Header", f"unreadable: {exc}")]
        rows.append(("Resolving power (header)", f"{_number(found[1])} ({found[0]})" if found else "not stated"))
    finite = flux[np.isfinite(flux)]
    if finite.size:
        rows.append(("Flux range", f"{finite.min():.4g} – {finite.max():.4g}"))
    if finite.size < flux.size:
        rows.append(("Non-finite flux", f"{flux.size - finite.size:,} points"))
    for warning in spectrum.warnings:
        rows.append(("Warning", warning))
    return rows
