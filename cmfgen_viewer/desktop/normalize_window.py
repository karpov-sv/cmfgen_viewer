"""Continuum normalization of one spectrum, with its own preview plot.

The plot shows the file as read, on its own wavelengths (before any display
transform), with the fitted continuum and the samples it was fitted to;
"Normalized" shows the result instead. Dragging on the plot adds continuum
windows or exclusions, which are also editable as ``[label,] min, max`` rows.
The fit follows each change; Apply creates the normalized spectrum, or
updates it when the window edits one.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

import numpy as np

from ..spectra.continuum import DEFAULT_SETTINGS, METHODS, continuum_settings, fit_continuum, parse_intervals
from .plot_panel import SpectrumPlot

REFIT_MS = 250
NUMBER_FIELDS = (("knot_spacing", "Knot spacing (Å, 0 = auto)", "spline", 0, 1e5, 10),
                 ("order", "Polynomial order", "polynomial", 0, 30, 1),
                 ("low_reject", "Reject below (σ)", None, 0.1, 100, 0.5),
                 ("high_reject", "Reject above (σ)", None, 0.1, 100, 0.5),
                 ("iterations", "Clipping rounds", None, 0, 100, 1))
WINDOW_COLOR, EXCLUSION_COLOR = "#2ca02c", "#d9534f"


class NormalizeWindow:
    """*on_apply(entry, settings)* normalizes and returns the entry to edit next:
    the new normalized spectrum after the first Apply."""

    def __init__(self, master, entry, on_apply):
        self.on_apply, self.pending, self.result = on_apply, None, None
        self.top = tk.Toplevel(master)
        self.top.geometry("1150x720")
        controls = ttk.Frame(self.top, padding=8)
        controls.pack(side="right", fill="y")
        plot_frame = ttk.Frame(self.top)
        plot_frame.pack(side="left", fill="both", expand=True)
        self.plot = SpectrumPlot(plot_frame)
        self.plot.legend_on = True
        self._build_controls(controls)
        self.top.bind("<Escape>", lambda e: self.close())
        self.edit(entry)

    # Layout --------------------------------------------------------------
    def _build_controls(self, frame):
        method = ttk.LabelFrame(frame, text="Continuum", padding=6)
        method.pack(fill="x")
        self.method = tk.StringVar(value=DEFAULT_SETTINGS["method"])
        row = ttk.Frame(method)
        row.grid(row=0, column=0, columnspan=2, sticky="w")
        for value in METHODS:
            ttk.Radiobutton(row, text=value.capitalize(), value=value, variable=self.method,
                            command=self._method_changed).pack(side="left", padx=(0, 8))
        self.numbers, self.number_rows = {}, {}
        for index, (key, label, only, lo, hi, step) in enumerate(NUMBER_FIELDS, 1):
            text = ttk.Label(method, text=label)
            text.grid(row=index, column=0, sticky="w")
            box = ttk.Spinbox(method, from_=lo, to=hi, increment=step, width=8, command=self.schedule_fit)
            box.grid(row=index, column=1, sticky="e", padx=(6, 0), pady=1)
            box.bind("<KeyRelease>", lambda e: self.schedule_fit())
            self.numbers[key] = box
            if only:
                self.number_rows[key] = (only, text, box)
        drag = ttk.LabelFrame(frame, text="Dragging on the plot", padding=6)
        drag.pack(fill="x", pady=(8, 0))
        self.drag = tk.StringVar(value="windows")
        for value, label in (("windows", "adds a continuum window"), ("exclusions", "adds an exclusion"),
                             ("zoom", "zooms")):
            ttk.Radiobutton(drag, text=label, value=value, variable=self.drag,
                            command=self._drag_changed).pack(anchor="w")
        self.texts = {}
        for key, title, height in (("windows", "Continuum windows (all samples if empty)", 8),
                                   ("exclusions", "Exclusions (never fitted)", 4)):
            heading = ttk.Frame(frame)
            heading.pack(fill="x", pady=(8, 2))
            ttk.Label(heading, text=title).pack(side="left")
            ttk.Button(heading, text="Clear", width=5,
                       command=lambda key=key: self.set_text(key, "")).pack(side="right")
            text = tk.Text(frame, height=height, width=36, wrap="none", undo=True, font="TkFixedFont")
            text.pack(fill="x")
            text.bind("<<Modified>>", lambda e, key=key: self._modified(key))
            self.texts[key] = text
        ttk.Label(frame, foreground="gray", wraplength=300, justify="left", text=(
            "One interval per line: [label,] min, max in Å, in the file's own wavelengths.")).pack(anchor="w")
        self.normalized = tk.BooleanVar()
        ttk.Checkbutton(frame, text="Show the normalized spectrum", variable=self.normalized,
                        command=self.show_result).pack(anchor="w", pady=(8, 0))
        self.status = ttk.Label(frame, wraplength=300, justify="left")
        self.status.pack(anchor="w", pady=(8, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(side="bottom", fill="x")
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        self.apply_button = ttk.Button(buttons, command=self.apply)
        self.apply_button.pack(side="right", padx=(0, 4))

    # State ---------------------------------------------------------------
    def edit(self, entry) -> None:
        """Show *entry*: the file as read, with its continuum settings if normalized."""
        self.entry = entry
        self.raw = entry.raw or entry.data
        self.top.title(f"Continuum — {self.raw.name}")
        self.apply_button.config(text="Update" if entry.continuum else "Create normalized spectrum")
        settings = {**DEFAULT_SETTINGS, **(entry.continuum or {})}
        self.method.set(settings["method"])
        for key, box in self.numbers.items():
            box.set(f"{settings[key]:g}")
        for key in self.texts:
            self._replace(key, settings[key])
        self.plot.set_labels(self.raw.medium, "Normalized flux" if self.raw.flux_mode == "normalized" else
                             "F_λ (erg s⁻¹ cm⁻² Å⁻¹)")
        self._method_changed()
        self._drag_changed()
        self.fit()
        self.plot.reset_view()  # also fits the flux

    def settings(self) -> dict:
        """The settings as entered; raises ValueError if they are invalid."""
        values = {key: box.get().strip() for key, box in self.numbers.items()}
        values.update(method=self.method.get(), **{key: text.get("1.0", "end-1c") for key, text in self.texts.items()})
        return continuum_settings(values)

    def _method_changed(self):
        for key, (only, label, box) in self.number_rows.items():
            state = "!disabled" if self.method.get() == only else "disabled"
            label.state([state]); box.state([state])
        self.schedule_fit()

    def _drag_changed(self):
        mode = self.drag.get()
        if mode == "zoom":
            self.plot.set_span_callback(None)
        else:
            color = WINDOW_COLOR if mode == "windows" else EXCLUSION_COLOR
            self.plot.set_span_callback(lambda low, high: self.add_interval(mode, low, high), color)

    def add_interval(self, key: str, low: float, high: float) -> None:
        current = self.texts[key].get("1.0", "end-1c").rstrip()
        self.set_text(key, current + ("\n" if current else "") + f"{low:.2f}, {high:.2f}")

    def _replace(self, key, value):
        text = self.texts[key]
        text.delete("1.0", "end")
        text.insert("1.0", value)
        text.edit_modified(False)

    def set_text(self, key: str, value: str) -> None:
        text = self.texts[key]
        text.edit_separator()
        text.configure(autoseparators=False)  # one undo step
        self._replace(key, value)
        text.configure(autoseparators=True)
        text.edit_separator()
        self.schedule_fit()

    def _modified(self, key):
        if self.texts[key].edit_modified():
            self.texts[key].edit_modified(False)
            self.schedule_fit()

    # Fitting -------------------------------------------------------------
    def schedule_fit(self):
        if self.pending is not None:
            self.top.after_cancel(self.pending)
        self.pending = self.top.after(REFIT_MS, self.fit)

    def fit(self) -> dict | None:
        """Fit with the current settings and show the result; None if invalid."""
        if self.pending is not None:
            self.top.after_cancel(self.pending)
            self.pending = None
        try:
            settings = self.settings()
            self.result = fit_continuum(self.raw.wavelength, self.raw.flux, settings)
        except ValueError as exc:
            self.result = None
            self.status.config(text=str(exc), foreground="#b00020")
            self.apply_button.state(["disabled"])
            return None
        used = self.result["used"]
        self.status.config(foreground="", text=(
            f"Fitted {np.count_nonzero(used):,} of {np.count_nonzero(self.result['candidates']):,} samples in "
            f"the windows after {self.result['iterations']} clipping round"
            f"{'s' if self.result['iterations'] != 1 else ''}."))
        self.apply_button.state(["!disabled"])
        bands = []
        for key, color, alpha in (("windows", WINDOW_COLOR, 0.15), ("exclusions", EXCLUSION_COLOR, 0.18)):
            for row in parse_intervals(settings[key]):
                bands.append({**row, "color": color, "alpha": alpha})
        self.plot.set_markers([], bands)
        self.show_result(rescale=False)
        return self.result

    def show_result(self, rescale: bool = True) -> None:
        """Draw the file and its continuum, or the normalized spectrum; *rescale*
        fits the flux axis to the view."""
        x, flux = self.raw.wavelength, self.raw.flux
        series = {}
        if self.result is None:
            series["spectrum"] = (x, flux, "#888888", self.raw.name)
        elif self.normalized.get():
            continuum = self.result["continuum"]
            with np.errstate(divide="ignore", invalid="ignore"):
                normalized = np.where(continuum > 0, flux/continuum, np.nan)
            series["unity"] = (x[[0, -1]], np.ones(2), "#888888", "1")
            series["normalized"] = (x, normalized, self.entry.color, "Normalized")
        else:
            series["spectrum"] = (x, flux, "#aaaaaa", self.raw.name)
            series["fitted"] = (x, np.where(self.result["used"], flux, np.nan), self.entry.color, "Fitted samples")
            series["continuum"] = (x, self.result["continuum"], "#d62728", "Continuum")
        for key in set(self.plot.artists) - set(series):
            self.plot.remove_series(key)
        for key, (sx, sy, color, label) in series.items():
            self.plot.set_series(key, sx, sy, color=color, label=label, visible=True)
        if rescale:
            self.plot.fit_flux()

    def apply(self):
        if self.fit() is None:
            self.top.bell()
            return
        self.edit_after_apply(self.on_apply(self.entry, self.settings()))

    def edit_after_apply(self, entry) -> None:
        if entry is not None:
            self.entry = entry
            self.apply_button.config(text="Update")

    def close(self):
        if self.pending is not None:
            self.top.after_cancel(self.pending)
        self.top.destroy()

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())
