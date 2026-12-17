"""Line measurements: drag across a line on the main plot to measure it.

With "Fit and show Gaussians" ticked, each new measurement gets a Gaussian
fit, and the fits of the shown spectra are drawn over them (the chosen one
in purple) with the continuum they were measured against (dashed).
While the window is open (and "Dragging on the plot measures" is ticked),
dragging on the main plot measures the selected spectrum between the
dragged wavelengths, converted back to the file's own wavelengths. The
spectrum is measured as read, or as normalized, never with its display
transform. Measurements are kept per spectrum, and so saved in sessions.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import filedialog, ttk

from ..spectra.line_measure import measure_line, measurements_csv

MEASURE_COLOR = "#9467bd"
CONTINUUM_CHOICES = (("auto", "auto (1 if normalized, else a line)"), ("unity", "1 (normalized)"),
                     ("linear", "line through the range ends"))
COLUMNS = (("spectrum", "Spectrum", 150), ("line", "Line", 90), ("range", "Range (Å)", 120),
           ("ew", "EW (Å)", 70), ("ew_err", "±", 55), ("centroid", "Centroid (Å)", 85),
           ("velocity", "v (km/s)", 65), ("fwhm", "FWHM (Å)", 65), ("gauss", "Gauss FWHM", 75))


def _fmt(value, pattern: str = "{:.3f}") -> str:
    return "" if value is None else pattern.format(value)


def measurement_details(m: dict) -> str:
    """Every value of one measurement, as lines of text."""
    lines = [f"{m.get('spectrum', '')}: {m['low']:.2f}–{m['high']:.2f} Å ({m.get('medium', '')}), "
             f"{m['points']} samples, continuum {'1' if m['continuum'] == 'unity' else 'a line through the ends'}",
             f"EW {m['ew']:.4f}{' ± ' + _fmt(m['ew_err'], '{:.4f}') if m['ew_err'] is not None else ''} Å "
             f"({'absorption' if m['ew'] >= 0 else 'emission'})",
             f"Centroid {m['centroid']:.3f} Å; {'minimum' if m['ew'] >= 0 else 'maximum'} "
             f"{m['extremum']:.4f} × continuum at {m['extremum_wavelength']:.3f} Å; FWHM {_fmt(m['fwhm'])} Å"]
    if m.get("line_label"):
        lines.append(f"Nearest line {m['line_label']} {m['line_wavelength']:.3f} Å: v = {m['velocity']:+.1f} km/s")
    if m.get("line_flux") is not None:
        lines.append(f"Line flux {m['line_flux']:.4g} erg s⁻¹ cm⁻²")
    gauss = m.get("gaussian")
    if gauss:
        text = (f"Gaussian: centre {gauss['center']:.3f}{' ± ' + _fmt(gauss['center_err']) if gauss['center_err'] else ''}"
                f" Å, FWHM {gauss['fwhm']:.3f} Å, depth {gauss['depth']:.4f}, EW {gauss['ew']:.4f} Å")
        if gauss.get("velocity") is not None:
            text += f", v = {gauss['velocity']:+.1f} km/s"
        lines.append(text)
    elif "gaussian" in m and m.get("gaussian_requested"):
        lines.append("Gaussian: the fit did not converge")
    return "\n".join(lines)


class MeasureWindow:
    """Uses the app's plot, selection and coordinate conversions."""

    def __init__(self, app):
        self.app = app
        self.rows = {}  # tree row -> (entry, measurement)
        self.top = tk.Toplevel(app.root)
        self.top.title("Line measurements")
        self.top.geometry("900x420")
        frame = ttk.Frame(self.top, padding=8)
        frame.pack(fill="both", expand=True)
        options = ttk.Frame(frame)
        options.pack(fill="x")
        ttk.Label(options, text="Continuum").pack(side="left")
        self.continuum = tk.StringVar(value=CONTINUUM_CHOICES[0][1])
        ttk.Combobox(options, textvariable=self.continuum, values=[label for _, label in CONTINUUM_CHOICES],
                     state="readonly", width=30).pack(side="left", padx=(4, 12))
        self.gaussian = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Fit and show Gaussians", variable=self.gaussian,
                        command=app.draw_overlays).pack(side="left", padx=(0, 12))
        self.dragging = tk.BooleanVar(value=True)
        ttk.Checkbutton(options, text="Dragging on the plot measures", variable=self.dragging,
                        command=self._dragging_changed).pack(side="left")
        self.status = ttk.Label(frame, foreground="gray", text=(
            "Drag across a line on the plot to measure the selected spectrum."))
        self.status.pack(anchor="w", pady=(6, 4))
        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(table, columns=[key for key, _, _ in COLUMNS], show="headings",
                                 selectmode="extended", height=8)
        for key, title, width in COLUMNS:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, anchor="w" if key in ("spectrum", "line", "range") else "e")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._selected())
        self.tree.bind("<Double-1>", lambda e: self.zoom_to_selected())
        for key in ("<Delete>", "<BackSpace>"):
            self.tree.bind(key, lambda e: self.remove_selected())
        self.details = ttk.Label(frame, justify="left", font="TkFixedFont")
        self.details.pack(anchor="w", fill="x", pady=(6, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(6, 0))
        ttk.Button(buttons, text="Copy", command=self.copy).pack(side="left")
        ttk.Button(buttons, text="Save CSV…", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Remove", command=self.remove_selected).pack(side="left", padx=(12, 0))
        ttk.Button(buttons, text="Clear all", command=self.clear).pack(side="left")
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        self.top.bind("<Escape>", lambda e: self.close())
        self.top.protocol("WM_DELETE_WINDOW", self.close)
        self._dragging_changed()
        self.refresh()

    # Measuring -----------------------------------------------------------
    def _dragging_changed(self):
        self.app.plot.set_span_callback(self.measure_display if self.dragging.get() else None, MEASURE_COLOR)

    def continuum_mode(self) -> str:
        return next(key for key, label in CONTINUUM_CHOICES if label == self.continuum.get())

    def measure_display(self, low: float, high: float) -> dict | None:
        """Measure the selected spectrum between two plotted wavelengths."""
        _, entry = self.app.selected()
        if entry is None:
            self.status.config(text="Select a spectrum to measure.", foreground="#b00020")
            self.top.bell()
            return None
        low, high = sorted(self.app.from_display(entry, [low, high]))
        return self.measure(entry, low, high)

    def measure(self, entry, low: float, high: float) -> dict | None:
        """Measure *entry* between two of its file wavelengths and list the result."""
        data = entry.data
        try:
            result = measure_line(data.wavelength, data.flux, low, high, flux_err=data.flux_err,
                                  flux_mode=data.flux_mode, continuum=self.continuum_mode(),
                                  gaussian=self.gaussian.get(), lines=self.app.measure_lines(data.medium))
        except ValueError as exc:
            self.status.config(text=f"{entry.name}: {exc}", foreground="#b00020")
            self.top.bell()
            return None
        result.update(medium=data.medium, gaussian_requested=self.gaussian.get())
        entry.measurements.append(result)
        self.status.config(text=f"Measured {entry.name} at {low:.2f}–{high:.2f} Å.", foreground="")
        self.refresh(select=(entry, result))
        return result

    # Table ---------------------------------------------------------------
    def measured(self):
        """(entry, measurement) of every open spectrum, in list order."""
        return [(entry, m) for entry in self.app.ordered_entries() for m in entry.measurements]

    def refresh(self, select=None) -> None:
        self.tree.delete(*self.tree.get_children())
        self.rows = {}
        for entry, m in self.measured():
            gauss = m.get("gaussian") or {}
            row = self.tree.insert("", "end", values=(
                entry.name, m.get("line_label") or "", f"{m['low']:.2f}–{m['high']:.2f}", _fmt(m["ew"]),
                _fmt(m["ew_err"]), _fmt(m["centroid"], "{:.2f}"), _fmt(m["velocity"], "{:+.1f}"),
                _fmt(m["fwhm"], "{:.2f}"), _fmt(gauss.get("fwhm"), "{:.2f}")))
            self.rows[row] = (entry, m)
            if select is not None and select[0] is entry and select[1] is m:
                self.tree.selection_set(row)
                self.tree.see(row)
        self._selected()

    def selected_rows(self):
        return [self.rows[row] for row in self.tree.selection() if row in self.rows]

    def _selected(self):
        chosen = self.selected_rows()
        if chosen:
            entry, m = chosen[-1]
            self.details.config(text=measurement_details({**m, "spectrum": entry.name}))
            self.app.highlight_measurement(entry, m)
        else:
            self.details.config(text="")
            self.app.highlight_measurement(None, None)

    def zoom_to_selected(self):
        chosen = self.selected_rows()
        if chosen:
            entry, m = chosen[-1]
            low, high = self.app.to_display(entry, [m["low"], m["high"]])
            pad = 0.25*(high - low)
            self.app.plot.zoom_to(low - pad, high + pad)

    def remove_selected(self):
        for entry, m in self.selected_rows():
            entry.measurements[:] = [item for item in entry.measurements if item is not m]
        self.refresh()

    def clear(self):
        for entry in self.app.ordered_entries():
            entry.measurements.clear()
        self.refresh()

    def csv_text(self, delimiter: str = ",", rows=None) -> str:
        rows = rows if rows is not None else self.measured()
        return measurements_csv([{**m, "spectrum": entry.name} for entry, m in rows], delimiter)

    def copy(self):
        """Selected rows (or all) as tab-separated text, for spreadsheets."""
        text = self.csv_text("\t", self.selected_rows() or None)
        self.top.clipboard_clear()
        self.top.clipboard_append(text)
        return text

    def save(self, path=None):
        if path is None:
            path = filedialog.asksaveasfilename(parent=self.top, title="Save measurements",
                                                defaultextension=".csv",
                                                filetypes=[("CSV", "*.csv"), ("All files", "*")])
        if path:
            with open(path, "w", encoding="utf-8", newline="") as handle:
                handle.write(self.csv_text())

    def close(self):
        self.app.plot.set_span_callback(None)
        self.top.destroy()
        self.app.highlight_measurement(None, None)  # the window gone, this also removes the overlays

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())
