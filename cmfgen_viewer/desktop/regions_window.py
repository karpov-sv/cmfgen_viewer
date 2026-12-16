"""Editor for the diagnostic regions of one spectrum, as in the web grid fit.

Windows restrict a grid fit to their union, and exclusions remove samples, in
the observed frame: the spectrum's own file wavelengths, before its display
velocity, in its air/vacuum convention. One ``[label,] min, max`` per line.
Edits apply as they are typed; the check below the fields is the one the fit
runs.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..spectra.fit_regions import append_telluric_exclusions, parse_fit_regions, validate_fit_region_samples
from ..spectra.line_catalog import telluric_bands

FIELDS = (("windows", "Windows (fit only inside these)", "He I 4471, 4455, 4485"),
          ("exclusions", "Exclusions (never fitted)", "Telluric O₂ B, 6860, 6970"))


def region_summary(texts: dict | None) -> str:
    """"2 windows, 1 exclusion", "none", or the first problem."""
    texts = texts or {}
    try:
        regions = parse_fit_regions(texts.get("windows", ""), texts.get("exclusions", ""))
    except ValueError as exc:
        return f"invalid: {exc}"
    windows, exclusions = len(regions["windows"]), len(regions["exclusions"])
    if not windows and not exclusions:
        return "none (whole range)"
    parts = [f"{windows} window{'s' if windows != 1 else ''}"] if windows else []
    if exclusions:
        parts.append(f"{exclusions} exclusion{'s' if exclusions != 1 else ''}")
    return ", ".join(parts)


class RegionsWindow:
    """*on_change(texts)* runs after every edit; *view_range()* gives the plotted
    range in the spectrum's file wavelengths."""

    def __init__(self, master, entry, on_change, view_range):
        self.entry, self.on_change, self.view_range = entry, on_change, view_range
        self.top = tk.Toplevel(master)
        self.top.title(f"Diagnostic regions — {entry.name}")
        self.top.geometry("520x470")
        frame = ttk.Frame(self.top, padding=8)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, wraplength=500, justify="left", text=(
            f"One interval per line: label, min, max (or min, max), in this file's {entry.data.medium} "
            "wavelengths in Å, before its display velocity. Windows must not overlap; exclusions override "
            "them. Changes apply to the next fit.")).pack(anchor="w")
        self.texts = {}
        for key, title, example in FIELDS:
            heading = ttk.Frame(frame)
            heading.pack(fill="x", pady=(8, 2))
            ttk.Label(heading, text=title).pack(side="left")
            ttk.Label(heading, text=f"e.g. {example}", foreground="gray").pack(side="right")
            text = tk.Text(frame, height=5, width=60, wrap="none", undo=True, font="TkFixedFont")
            text.pack(fill="both", expand=True)
            text.insert("1.0", (entry.regions or {}).get(key, ""))
            text.edit_modified(False)
            text.bind("<<Modified>>", lambda e, key=key: self._modified(key))
            self.texts[key] = text
            buttons = ttk.Frame(frame)
            buttons.pack(fill="x", pady=(2, 0))
            ttk.Button(buttons, text="Add plotted range", command=lambda key=key: self.add_view(key)).pack(side="left")
            if key == "exclusions":
                ttk.Button(buttons, text="Add telluric bands", command=self.add_tellurics).pack(side="left")
            ttk.Button(buttons, text="Clear", command=lambda key=key: self.set_text(key, "")).pack(side="left")
        self.status = ttk.Label(frame, wraplength=500, justify="left")
        self.status.pack(anchor="w", pady=(8, 0))
        bottom = ttk.Frame(frame)
        bottom.pack(fill="x", pady=(6, 0))
        ttk.Button(bottom, text="Close", command=self.close).pack(side="right")
        self.top.bind("<Escape>", lambda e: self.close())
        self._update_status()

    def get(self) -> dict:
        return {key: text.get("1.0", "end-1c") for key, text in self.texts.items()}

    def set_text(self, key: str, value: str) -> None:
        text = self.texts[key]
        text.edit_separator()
        text.configure(autoseparators=False)  # one undo step
        text.delete("1.0", "end")
        text.insert("1.0", value)
        text.configure(autoseparators=True)
        text.edit_separator()
        self._changed()

    def _append(self, key: str, row: str) -> None:
        current = self.texts[key].get("1.0", "end-1c").rstrip()
        self.set_text(key, current + ("\n" if current else "") + row)

    def add_view(self, key: str) -> None:
        bounds = self.view_range(self.entry)
        if len(bounds) == 2 and bounds[0] < bounds[1]:
            self._append(key, f"{bounds[0]:.2f}, {bounds[1]:.2f}")

    def add_tellurics(self) -> None:
        bands = [{**band, "label": f"Telluric {band['label']}"} for band in telluric_bands(self.entry.data.medium)]
        coverage = (float(self.entry.data.wavelength[0]), float(self.entry.data.wavelength[-1]))
        try:
            text, added = append_telluric_exclusions(self.get()["exclusions"], bands, coverage)
        except ValueError as exc:
            self.status.config(text=str(exc), foreground="#b00020")
            return
        if added:
            self.set_text("exclusions", text)
        else:
            self.status.config(text="No telluric band overlaps this spectrum without an exclusion already.",
                               foreground="")

    def close(self):
        self.top.destroy()

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())

    def _modified(self, key):
        if self.texts[key].edit_modified():
            self.texts[key].edit_modified(False)
            self._changed()

    def _changed(self):
        texts = self.get()
        self.entry.regions = texts if any(texts.values()) else None
        self._update_status()
        self.on_change(self.entry)

    def _update_status(self):
        texts = self.get()
        try:
            regions = parse_fit_regions(texts["windows"], texts["exclusions"])
            if regions["windows"] or regions["exclusions"]:
                validate_fit_region_samples(self.entry.data.wavelength, regions)
        except ValueError as exc:
            self.status.config(text=str(exc), foreground="#b00020")
            return
        self.status.config(text=f"Selection: {region_summary(texts)}.", foreground="")
