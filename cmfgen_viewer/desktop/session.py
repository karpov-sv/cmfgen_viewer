"""Desktop viewer state and its session file.

A session records which files are open, their wavelength medium, colour,
visibility and transform, plus the view settings, the last grid fit of each
spectrum, which fitted grid models were added and the continuum settings of
normalized spectra and the line measurements of each spectrum. It stores file paths and
grid references, not data, so reopening reads the files again. A path is saved both absolute and
relative to the session file, so a folder of spectra plus its session can
be moved together.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path

from ..spectra.continuum import continuum_settings, normalize_spectrum
from ..spectra.display import DisplaySpectrum, DisplayTransform
from ..spectra.spectrum_files import SpectrumFile, load_spectrum_file
from ..spectra.spectrum_grid_fit import load_grid_model
from ..spectra.wavelengths import normalize_wavelength_medium

SESSION_VERSION = 1
PALETTE = ("#1f77b4", "#d62728", "#2ca02c", "#ff7f0e", "#9467bd", "#8c564b",
           "#e377c2", "#17becf", "#7f7f7f", "#bcbd22")


@dataclass
class SpectrumEntry:
    """An open spectrum: the file contents, its display cache and settings."""
    data: SpectrumFile
    color: str
    visible: bool = True
    transform: DisplayTransform = field(default_factory=DisplayTransform)
    grid_model: dict | None = None  # model_reference() of a fitted grid model
    fit: dict | None = None  # the last grid fit: {"settings", "status", "error", "results"}
    regions: dict | None = None  # diagnostic region text: {"windows": str, "exclusions": str}
    continuum: dict | None = None  # continuum_settings() that normalized *raw* into *data*
    raw: SpectrumFile | None = None  # the file as read, for a normalized spectrum
    measurements: list = field(default_factory=list)  # line_measure.measure_line() results

    def __post_init__(self):
        self.display = DisplaySpectrum(self.data.wavelength, self.data.flux, self.data.medium)

    def set_continuum(self, settings: dict) -> None:
        """Normalize the file as read by a continuum fitted with *settings*."""
        raw = self.raw or self.data
        settings = continuum_settings(settings)
        self.data, self.raw, self.continuum = normalize_spectrum(raw, settings), raw, settings
        self.__post_init__()

    @property
    def name(self) -> str:
        return self.data.name

    def with_medium(self, medium: str) -> "SpectrumEntry":
        """The same file read on another wavelength convention."""
        medium = normalize_wavelength_medium(medium)
        raw = replace(self.raw, medium=medium) if self.raw is not None else None
        return SpectrumEntry(replace(self.data, medium=medium), self.color, self.visible, self.transform,
                             self.grid_model, self.fit, self.regions, self.continuum, raw, self.measurements)


@dataclass
class ViewSettings:
    medium: str = "air"  # wavelength convention of the plot axis
    log_x: bool = False
    log_y: bool = False
    normalize: bool = False
    legend: bool = True
    grid: bool = True
    line_groups: list[str] = field(default_factory=list)
    lines_follow_selected: bool = False
    tellurics: bool = False
    custom_lines: str = ""  # parse_custom_lines() text: wavelength and label per row
    custom_lines_medium: str = "air"
    zoom_width: float = 300.0  # Å, the window "Zoom to" opens around a line
    xlim: list[float] | None = None
    ylim: list[float] | None = None

    @classmethod
    def from_dict(cls, values: dict) -> "ViewSettings":
        view = cls(**{key: values[key] for key in cls.__dataclass_fields__ if key in values})
        view.medium = normalize_wavelength_medium(view.medium)
        view.custom_lines_medium = normalize_wavelength_medium(view.custom_lines_medium)
        view.custom_lines = str(view.custom_lines)
        if not (isinstance(view.zoom_width, (int, float)) and view.zoom_width > 0):
            view.zoom_width = 300.0
        for limits in (view.xlim, view.ylim):
            if limits is not None and (len(limits) != 2 or not all(isinstance(v, (int, float)) for v in limits)):
                raise ValueError("Invalid saved axis limits")
        return view


def open_entry(path, *, color: str, medium: str | None = None, visible: bool = True,
               transform: DisplayTransform | None = None, grid_model: dict | None = None,
               fit: dict | None = None, grid_config: dict | None = None,
               regions: dict | None = None, continuum: dict | None = None,
               measurements: list | None = None) -> SpectrumEntry:
    """Open a file, or with *grid_model* the referenced grid model instead,
    normalized by a continuum fitted with the *continuum* settings if given.

    *grid_config* may name grid roots (e.g. "bosz_root") other than data/.
    """
    data = load_grid_model(grid_model, grid_config) if grid_model else load_spectrum_file(path, medium=medium)
    entry = SpectrumEntry(data, color, visible, transform or DisplayTransform(), grid_model, fit, regions,
                          measurements=list(measurements or []))
    if continuum is not None:
        entry.set_continuum(continuum)
    return entry


def next_color(entries) -> str:
    used = {entry.color for entry in entries}
    return next((color for color in PALETTE if color not in used), PALETTE[len(entries) % len(PALETTE)])


def save_session(path, entries, view: ViewSettings) -> None:
    path = Path(path)
    spectra = []
    for entry in entries:
        try:
            relative = os.path.relpath(entry.data.path, path.resolve().parent)
        except ValueError:  # another drive on Windows
            relative = None
        spectra.append({"path": str(entry.data.path), "relative_path": relative, "medium": entry.data.medium,
                        "color": entry.color, "visible": entry.visible, "transform": asdict(entry.transform),
                        "grid_model": entry.grid_model, "fit": entry.fit, "regions": entry.regions,
                        "continuum": entry.continuum, "measurements": entry.measurements})
    payload = {"format": "cmfgen-spectra-session", "version": SESSION_VERSION,
               "view": asdict(view), "spectra": spectra}
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def _region_texts(value) -> dict | None:
    if not isinstance(value, dict):
        return None
    texts = {key: str(value.get(key) or "") for key in ("windows", "exclusions")}
    return texts if any(texts.values()) else None


def read_session(path) -> tuple[list[dict], ViewSettings]:
    """Saved spectrum settings (with a resolved "path") and the view."""
    path = Path(path)
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("format") != "cmfgen-spectra-session" or payload.get("version") != SESSION_VERSION:
        raise ValueError(f"{path.name} is not a version {SESSION_VERSION} spectrum session")
    rows = []
    for item in payload.get("spectra", []):
        saved = Path(item["path"])
        relative = item.get("relative_path")
        candidate = path.resolve().parent/relative if relative else None
        # Prefer the original location; fall back to the moved folder.
        resolved = saved if saved.is_file() or candidate is None or not candidate.is_file() else candidate
        rows.append({"path": resolved, "medium": normalize_wavelength_medium(item.get("medium", "vacuum")),
                     "color": str(item.get("color") or PALETTE[len(rows) % len(PALETTE)]),
                     "visible": bool(item.get("visible", True)),
                     "transform": DisplayTransform.from_dict(item.get("transform", {})),
                     "grid_model": item.get("grid_model") or None, "fit": item.get("fit") or None,
                     "regions": _region_texts(item.get("regions")),
                     "continuum": item.get("continuum") if isinstance(item.get("continuum"), dict) else None,
                     "measurements": [m for m in item.get("measurements") or [] if isinstance(m, dict)]})
    return rows, ViewSettings.from_dict(payload.get("view", {}))
