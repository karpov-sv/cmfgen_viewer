"""Desktop spectrum viewer: overlay, transform and compare spectra.

Run with `python3 cmfgen_spectra.py [files...] [--session FILE]`. Needs Tk
(part of Python) and matplotlib. All reading and transforms come from the
`spectra` layer; this module holds only the interface.
"""

from __future__ import annotations

import argparse
import math
import tkinter as tk
from tkinter import colorchooser, filedialog, messagebox, ttk

from ..spectra.constants import LIGHT_SPEED_KM_PER_S
from ..spectra.display import DisplayTransform
from ..spectra.fit_regions import parse_region_rows
from ..spectra.line_catalog import line_groups, parse_custom_lines, reference_lines, telluric_bands
from ..spectra.line_measure import gaussian_profile
from ..spectra.spectrum_grid_fit import fit_mode, fitted_transform, model_reference
from ..spectra.wavelengths import air_to_vacuum, vacuum_to_air
from .fit_panel import FitPanel
from .widgets import Tooltip
from .menus import APP_NAME, build_menus
from .session import SpectrumEntry, ViewSettings, next_color, open_entry, read_session, save_session

SESSION_TYPES = [("Spectrum session", "*.json"), ("All files", "*")]


class ScrollablePanel(ttk.Frame):
    """A vertical panel that scrolls when its contents are taller than the window."""

    def __init__(self, master):
        super().__init__(master)
        background = ttk.Style().lookup("TFrame", "background") or None
        self.canvas = tk.Canvas(self, highlightthickness=0, borderwidth=0, background=background)
        self.bar = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=self.bar.set)
        self.inner = ttk.Frame(self.canvas, padding=6)
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.pack(side="left", fill="y", expand=True)
        self.inner.bind("<Configure>", lambda e: self._resize())
        self.canvas.bind("<Configure>", lambda e: self._resize())
        # Scroll with the wheel while the pointer is over the panel.
        self.bind("<Enter>", lambda e: self._wheel(True))
        self.bind("<Leave>", lambda e: self._wheel(False))

    def _resize(self):
        self.canvas.configure(scrollregion=(0, 0, self.inner.winfo_reqwidth(), self.inner.winfo_reqheight()),
                              width=self.inner.winfo_reqwidth())
        needed = self.inner.winfo_reqheight() > self.canvas.winfo_height() > 1
        if needed and not self.bar.winfo_ismapped():
            self.bar.pack(side="left", fill="y")
        elif not needed and self.bar.winfo_ismapped():
            self.bar.pack_forget()
            self.canvas.yview_moveto(0)

    def _wheel(self, active):
        for sequence in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            if active:
                self.bind_all(sequence, self._scroll)
            else:
                self.unbind_all(sequence)

    def _scroll(self, event):
        if not self.bar.winfo_ismapped() or isinstance(event.widget, ttk.Treeview):
            return  # the spectrum list scrolls itself
        if event.num == 4 or event.delta > 0:
            self.canvas.yview_scroll(-1, "units")
        elif event.num == 5 or event.delta < 0:
            self.canvas.yview_scroll(1, "units")


def dot_grid_icon(color: str = "#333333", size: int = 14, dot: int = 2, gap: int = 3) -> tk.PhotoImage:
    """A 3×3 grid of square dots: the "open from grid" icon (the ▦ glyph reads as a black square)."""
    image = tk.PhotoImage(width=size, height=size)
    start = (size - 3*dot - 2*gap)//2
    for i in range(3):
        for j in range(3):
            x, y = start + i*(dot + gap), start + j*(dot + gap)
            image.put(color, to=(x, y, x + dot, y + dot))
    return image


class Param:
    """One row: label, a slider for live dragging, and a box for exact values.

    The controls show the stored value times *factor* (velocity in km/s for
    a stored redshift); *on_change* and *show* use the stored value.
    """

    def __init__(self, parent, row, label, lo, hi, decimals, on_change, *, limits=None, factor=1.0):
        self.on_change, self.fmt, self.factor = on_change, f"%.{decimals}f", factor
        self.limits = limits or (lo, hi)
        self.var = tk.DoubleVar(value=0.0)
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w")
        ttk.Scale(parent, from_=lo, to=hi, variable=self.var, command=self._from_scale, length=120).grid(
            row=row, column=1, sticky="ew", padx=4, pady=1)
        self.spin = ttk.Spinbox(parent, from_=self.limits[0], to=self.limits[1], increment=10**-decimals,
                                width=9, format=self.fmt, command=self._from_spin)
        self.spin.grid(row=row, column=2, sticky="e")
        self.spin.bind("<Return>", lambda e: self._from_spin())
        self.spin.bind("<FocusOut>", lambda e: self._from_spin())

    def _from_scale(self, value):
        value = float(value)
        self.spin.set(self.fmt % value)
        self.on_change(value/self.factor)

    def _from_spin(self):
        try:
            value = min(max(float(self.spin.get()), self.limits[0]), self.limits[1])
        except ValueError:
            return
        self.spin.set(self.fmt % value)
        self.var.set(value)
        self.on_change(value/self.factor)

    def show(self, value):
        value *= self.factor
        self.var.set(value)
        self.spin.set(self.fmt % value)


class SpectrumApp:
    def __init__(self, root: tk.Tk, *, fit_pool_size: int = 0, grid_config: dict | None = None):
        from .plot_panel import SpectrumPlot  # imports the TkAgg backend

        self.root = root
        root.title(APP_NAME)
        # Fit the screen; the side panel scrolls if it is still too tall.
        root.geometry(f"{min(1400, root.winfo_screenwidth() - 40)}x{min(860, root.winfo_screenheight() - 120)}")
        self.entries: dict[str, object] = {}  # tree row id -> SpectrumEntry
        self.view = ViewSettings()
        self.grid_config = grid_config or {}  # grid roots other than data/, e.g. {"bosz_root": ...}
        self.custom_lines, self.custom_medium, self.custom_window = "", "air", None
        self.grid_browser = self.normalize_window = self.measure_window = None
        self.highlight = (None, None)  # (entry, measurement) drawn as a band

        status = ttk.Frame(root)
        status.pack(side="bottom", fill="x")
        self.cursor = ttk.Label(status)
        self.cursor.pack(side="left", padx=6)
        self.info = ttk.Label(status)
        self.info.pack(side="right", padx=6)
        side = ScrollablePanel(root)
        side.pack(side="left", fill="y")
        panel = side.inner
        plot_frame = ttk.Frame(root)
        plot_frame.pack(side="left", fill="both", expand=True)
        self.plot = SpectrumPlot(plot_frame, on_cursor=self._cursor,
                                 on_drawn=lambda ms: self.info.config(text=f"drawn in {ms:.0f} ms"))
        self._build_list(panel)
        # Aqua pads notebook panes by 18 px a side; the panel needs the width.
        ttk.Style(root).configure("Panel.TNotebook", padding=(-8, 0, -8, -8))
        self.tabs = ttk.Notebook(panel, style="Panel.TNotebook")
        self.tabs.pack(fill="both", expand=True, pady=(4, 0))
        display = ttk.Frame(self.tabs, padding=(0, 4, 0, 0))
        self._build_transform(display)
        self._build_view(display)
        self._build_lines(display)
        self.fit_panel = FitPanel(self.tabs, view_range=self.view_range, on_add=self.add_fitted_model,
                                  pool_size=fit_pool_size, grid_config=self.grid_config,
                                  on_regions=lambda entry: self.draw_markers())
        self.tabs.add(display, text="Display")
        self.tabs.add(self.fit_panel, text="Fit")
        # After idle: the Fit tab fills itself when first mapped, changing its height.
        self.tabs.bind("<<NotebookTabChanged>>", lambda e: self.root.after_idle(self.fit_tab_height))
        self.spectrum_menu = None
        build_menus(self)  # after the panel: the menus share its variables
        self.update_labels()
        self._enable_controls()

    # Layout --------------------------------------------------------------
    def _build_list(self, panel):
        ttk.Label(panel, text="Spectra (double-click to show or hide)").pack(anchor="w")
        frame = ttk.Frame(panel)
        frame.pack(fill="both", expand=True)
        self.tree = ttk.Treeview(frame, columns=("shown",), height=7, selectmode="browse")
        self.tree.heading("#0", text="Name")
        self.tree.heading("shown", text="Shown")
        self.tree.column("#0", width=270)
        self.tree.column("shown", width=50, anchor="center")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._select())
        self.tree.bind("<Double-1>", self._toggle_visible)
        for key in ("<Delete>", "<BackSpace>"):
            self.tree.bind(key, lambda e: self.remove())
        # Compact symbol buttons with tooltips; plain (BMP) symbols render with Tk everywhere.
        buttons = ttk.Frame(panel)
        buttons.pack(fill="x", pady=4)
        self.swatch = tk.PhotoImage(width=12, height=12)
        self.grid_icon = dot_grid_icon()
        specs = (("＋", "Open spectrum files…", self.open_files, None),
                 (self.grid_icon, "Open models from a grid…", self.open_grid_browser, None),
                 ("−", "Remove the selected spectrum", self.remove, "remove_button"),
                 ("", "Colour of the selected spectrum…", self.choose_color, "color_button"),
                 ("ⓘ", "Information about the selected file…", self.show_info, "info_button"),
                 ("÷", "Normalize the continuum of the selected spectrum…", self.open_normalize,
                  "normalize_button"),
                 ("↔", "Measure lines by dragging on the plot…", self.open_measure, None))
        for index, (symbol, tip, command, name) in enumerate(specs):
            # Images sit over blank text so the buttons keep the common width.
            image = self.swatch if name == "color_button" else symbol if isinstance(symbol, tk.PhotoImage) else None
            options = {"image": image, "text": " ", "compound": "center"} if image else {"text": symbol}
            button = ttk.Button(buttons, style="Toolbutton", width=2, command=command, **options)
            button.pack(side="left", padx=(8 if index == 2 else 0, 0))  # a gap between opening and editing
            Tooltip(button, tip)
            if name:
                setattr(self, name, button)
        medium = ttk.Frame(panel)
        medium.pack(fill="x")
        ttk.Label(medium, text="File wavelengths are in").pack(side="left")
        self.native = tk.StringVar(value="vacuum")
        self.native_box = ttk.Combobox(medium, textvariable=self.native, values=("vacuum", "air"),
                                       width=8, state="readonly")
        self.native_box.pack(side="left", padx=4)
        self.native_box.bind("<<ComboboxSelected>>", lambda e: self.set_native_medium())

    def _build_transform(self, panel):
        group = ttk.LabelFrame(panel, text="Transform of the selected spectrum", padding=6)
        group.pack(fill="x", pady=4)
        group.columnconfigure(1, weight=1)
        # Velocity is stored as redshift z = v/c, as in the web viewer.
        rows = (("redshift", "Velocity (km/s)", -1000, 1000, 1, (-0.99*LIGHT_SPEED_KM_PER_S, 1e7)),
                ("broadening_km_s", "Broadening σ (km/s)", 0, 300, 1, (0, 5000)),
                # Symmetric, so the same control reddens and de-reddens.
                ("ebv", "E(B−V)", -5.0, 5.0, 3, (-10, 10)),
                ("r_v", "R_V", 2.0, 6.0, 2, (1, 10)),
                ("log_scale", "log₁₀ flux factor", -5, 5, 2, (-40, 40)),
                ("offset", "Offset", -2, 2, 3, (-1e30, 1e30)))
        self.params = {}
        for index, (name, label, lo, hi, decimals, limits) in enumerate(rows):
            self.params[name] = Param(group, index, label, lo, hi, decimals,
                                      lambda v, n=name: self.set_param(n, v), limits=limits,
                                      factor=LIGHT_SPEED_KM_PER_S if name == "redshift" else 1.0)
        self.apply_all = tk.BooleanVar()
        ttk.Checkbutton(group, text="Apply changes to all spectra", variable=self.apply_all).grid(
            row=len(rows), column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Button(group, text="Reset", command=self.reset_transform).grid(row=len(rows), column=2, sticky="e",
                                                                           pady=(4, 0))
        self.transform_group = group

    def _build_view(self, panel):
        view = ttk.LabelFrame(panel, text="View", padding=6)
        view.pack(fill="x", pady=4)
        self.medium = tk.StringVar(value=self.view.medium)
        row = ttk.Frame(view)
        row.pack(anchor="w")
        ttk.Label(row, text="Show wavelengths in").pack(side="left")
        for value in ("vacuum", "air"):
            ttk.Radiobutton(row, text=value, value=value, variable=self.medium,
                            command=self.redraw_all).pack(side="left")
        self.log_x, self.log_y = tk.BooleanVar(), tk.BooleanVar()
        self.normalize = tk.BooleanVar()
        self.legend, self.grid = tk.BooleanVar(value=True), tk.BooleanVar(value=True)
        for checks in ((("Log wavelength", self.log_x, self.set_scales), ("Log flux", self.log_y, self.set_scales)),
                       (("Divide each spectrum by its median", self.normalize, self.redraw_all),),
                       (("Legend", self.legend, self.set_legend), ("Grid", self.grid, self.set_grid))):
            row = ttk.Frame(view)
            row.pack(anchor="w")
            for text, var, command in checks:
                ttk.Checkbutton(row, text=text, variable=var, command=command).pack(side="left", padx=(0, 8))
        buttons = ttk.Frame(view)
        buttons.pack(fill="x", pady=(4, 0))
        ttk.Button(buttons, text="Reset view", command=self.plot.reset_view).pack(side="left")
        ttk.Button(buttons, text="Fit flux to view", command=self.plot.fit_flux).pack(side="left")
        # A jump menu, as the web viewer's "Zoom to": rebuilt when opened, so it
        # follows the shown spectra, convention, velocity and custom lines.
        row = ttk.Frame(view)
        row.pack(fill="x", pady=(4, 0))
        self.zoom_button = ttk.Menubutton(row, text="Zoom to")
        self.zoom_button.pack(side="left")
        self.zoom_button["menu"] = self.zoom_menu(self.zoom_button)
        ttk.Label(row, text="Line window").pack(side="left", padx=(8, 4))
        self.zoom_width = tk.StringVar(value="300")
        ttk.Spinbox(row, textvariable=self.zoom_width, from_=1, to=100000, increment=50, width=6).pack(side="left")
        ttk.Label(row, text="Å").pack(side="left", padx=(2, 0))

    def _build_lines(self, panel):
        lines = ttk.LabelFrame(panel, text="Reference lines", padding=6)
        lines.pack(fill="x", pady=4)
        self.groups = {}
        row = ttk.Frame(lines)
        row.pack(anchor="w")
        for name, info in line_groups().items():
            self.groups[name] = tk.BooleanVar()
            ttk.Checkbutton(row, text=info["label"], variable=self.groups[name],
                            command=self.draw_markers).pack(side="left")
        ttk.Button(row, text="Edit…", width=5, command=self.edit_custom_lines).pack(side="left")
        self.tellurics, self.follow = tk.BooleanVar(), tk.BooleanVar()
        self.show_regions = tk.BooleanVar(value=True)
        row = ttk.Frame(lines)
        row.pack(anchor="w")
        ttk.Checkbutton(row, text="Telluric bands", variable=self.tellurics,
                        command=self.draw_markers).pack(side="left", padx=(0, 8))
        ttk.Checkbutton(row, text="Diagnostic regions", variable=self.show_regions,
                        command=self.draw_markers).pack(side="left")
        ttk.Checkbutton(lines, text="Shift lines by the selected spectrum's velocity", variable=self.follow,
                        command=self.draw_markers).pack(anchor="w")

    # Spectra -------------------------------------------------------------
    def selected(self):
        selection = self.tree.selection()
        return (selection[0], self.entries[selection[0]]) if selection else (None, None)

    def add_entry(self, entry, *, select=True):
        tag = entry.color
        self.tree.tag_configure(tag, foreground=entry.color)
        row = self.tree.insert("", "end", text=entry.name, values=("✓" if entry.visible else "",), tags=(tag,))
        self.entries[row] = entry
        self._draw(row)
        if select:
            self.tree.selection_set(row)
        return row

    def open_files(self, paths=None):
        if paths is None:
            paths = filedialog.askopenfilenames(title="Open spectra")
        first = not self.entries
        errors = []
        for path in paths:
            try:
                entry = open_entry(path, color=next_color(list(self.entries.values())))
            except Exception as exc:  # report every unreadable file, keep the rest
                errors.append(f"{path}: {exc}")
                continue
            self.add_entry(entry)
            if entry.data.warnings:
                errors.extend(f"{entry.name}: {w}" for w in entry.data.warnings)
        if first and self.entries:
            self.plot.reset_view()
        self.update_labels()
        self._enable_controls()
        if errors:
            messagebox.showwarning("Spectra", "\n".join(errors))

    def open_grid_browser(self):
        from .grid_browser import GridBrowser

        if self.grid_browser is not None and self.grid_browser.exists():
            self.grid_browser.top.lift()
        else:
            self.grid_browser = GridBrowser(self.root, self.open_grid_models, grid_config=self.grid_config)
        return self.grid_browser

    def open_grid_models(self, models, mode):
        """Add grid models as spectra, at the selected spectrum's velocity if one is selected."""
        _, selected = self.selected()
        redshift = selected.transform.redshift if selected is not None else 0.0
        first = not self.entries
        errors, rows = [], []
        for model in models:
            try:
                entry = open_entry(None, color=next_color(list(self.entries.values())),
                                   grid_model=model_reference(model, mode),
                                   transform=DisplayTransform(redshift=redshift), grid_config=self.grid_config)
            except (OSError, ValueError, KeyError) as exc:
                errors.append(f"{model.get('model_name', '?')}: {exc}")
                continue
            rows.append(self.add_entry(entry))
        if first and self.entries:
            self.plot.reset_view()
        self.update_labels()
        self._enable_controls()
        if errors:
            messagebox.showwarning("Grid models", "\n".join(errors))
        return rows

    def remove(self):
        row, _ = self.selected()
        if row is None:
            return
        rows = list(self.tree.get_children())
        index = rows.index(row)
        self.tree.delete(row)
        del self.entries[row]
        self.plot.remove_series(row)
        remaining = self.tree.get_children()
        if remaining:
            self.tree.selection_set(remaining[min(index, len(remaining) - 1)])
        self.update_labels()
        self._enable_controls()
        self.draw_markers()
        self._measurements_changed()

    def close_all(self):
        for row in list(self.entries):
            self.tree.delete(row)
            self.plot.remove_series(row)
        self.entries.clear()
        self._enable_controls()
        self.draw_markers()
        self._measurements_changed()

    def choose_color(self):
        row, entry = self.selected()
        if entry is None:
            return
        color = colorchooser.askcolor(entry.color, title=f"Colour of {entry.name}")[1]
        if color:
            entry.color = color
            self.tree.tag_configure(color, foreground=color)
            self.tree.item(row, tags=(color,))
            self._draw(row)
            self._show_swatch()

    def _show_swatch(self):
        """The colour button shows the selected spectrum's colour."""
        _, entry = self.selected()
        self.swatch.put("#c8c8c8" if entry is None else entry.color, to=(0, 0, 12, 12))

    def show_info(self):
        from .info_window import InfoWindow

        _, entry = self.selected()
        if entry is not None:
            return InfoWindow(self.root, entry.data)

    def open_normalize(self):
        """The continuum window for the selected spectrum; one window at a time."""
        from .normalize_window import NormalizeWindow

        _, entry = self.selected()
        if entry is None:
            return None
        if self.normalize_window is not None and self.normalize_window.exists():
            self.normalize_window.edit(entry)
            self.normalize_window.top.lift()
        else:
            self.normalize_window = NormalizeWindow(self.root, entry, self.apply_continuum)
        return self.normalize_window

    def open_measure(self):
        """The line measurement window; while open, dragging on the plot measures."""
        from .measure_window import MeasureWindow

        if self.measure_window is not None and self.measure_window.exists():
            self.measure_window.top.lift()
        else:
            self.measure_window = MeasureWindow(self)
        return self.measure_window

    def ordered_entries(self):
        return [self.entries[row] for row in self.tree.get_children()]

    def measure_lines(self, medium):
        """Every catalog and custom line, at rest on the *medium* axis."""
        return reference_lines(medium, 0.0, parse_custom_lines(self.custom_lines, self.custom_medium)[0])

    def highlight_measurement(self, entry, measurement):
        self.highlight = (entry, measurement)
        self.draw_markers()

    def draw_overlays(self):
        """Gaussian fits of the shown spectra's measurements, with the continuum
        they were measured against, while the measurement window shows them."""
        window = self.measure_window
        curves = []
        if window is not None and window.exists() and window.gaussian.get():
            for entry in self.ordered_entries():
                if not entry.visible:
                    continue
                for measurement in entry.measurements:
                    profile = gaussian_profile(measurement)
                    if profile is None:
                        continue
                    x, flux, level = profile
                    options = {"transform": entry.transform, "source_medium": entry.data.medium,
                               "medium": self.medium.get(), "normalize": self.normalize.get()}
                    chosen = measurement is self.highlight[1]
                    shown_x, shown_level = entry.display.overlay(x, level, **options)
                    curves.append({"x": shown_x, "y": shown_level, "color": "#555555", "ls": "--", "lw": 0.8})
                    shown_x, shown_flux = entry.display.overlay(x, flux, **options)
                    curves.append({"x": shown_x, "y": shown_flux, "color": "#9467bd" if chosen else "#000000",
                                   "lw": 1.6 if chosen else 1.1})
        self.plot.set_curves(curves)

    def _measurements_changed(self):
        if self.measure_window is not None and self.measure_window.exists():
            self.measure_window.refresh()

    def apply_continuum(self, entry, settings):
        """Renormalize a normalized spectrum, or add one for *entry* and hide
        *entry*: their fluxes rarely share an axis. Returns the normalized entry."""
        source_row = next((row for row, value in self.entries.items() if value is entry), None)
        if source_row is None:
            messagebox.showerror("Continuum", f"{entry.name} is no longer open.")
            return None
        try:
            if entry.continuum is not None:
                entry.set_continuum(settings)
                self.tree.item(source_row, text=entry.name)
                self._draw(source_row)
                row = source_row
            else:
                normalized = SpectrumEntry(entry.data, next_color(list(self.entries.values())),
                                           transform=DisplayTransform(redshift=entry.transform.redshift),
                                           grid_model=entry.grid_model, regions=entry.regions)
                normalized.set_continuum(settings)
                if entry.visible:
                    self.toggle_visible(source_row)
                row = self.add_entry(normalized)
        except ValueError as exc:
            messagebox.showerror("Continuum", str(exc))
            return None
        self.tree.selection_set(row)
        self.update_labels()
        self._enable_controls()
        self.plot.fit_flux()
        return self.entries[row]

    def set_native_medium(self):
        row, entry = self.selected()
        if entry is not None and entry.data.medium != self.native.get():
            self.entries[row] = entry.with_medium(self.native.get())
            self._draw(row)
            self.fit_panel.show(self.entries[row])
            self.draw_markers()  # its regions are in the file's convention

    def _toggle_visible(self, event):
        row = self.tree.identify_row(event.y)
        if row:
            self.toggle_visible(row)

    def toggle_selected(self):
        row, _ = self.selected()
        if row:
            self.toggle_visible(row)

    def toggle_visible(self, row):
        entry = self.entries[row]
        entry.visible = not entry.visible
        self.tree.set(row, "shown", "✓" if entry.visible else "")
        self.plot.set_visible(row, entry.visible)
        self.update_labels()
        self.draw_overlays()

    def _select(self):
        _, entry = self.selected()
        if entry is not None:
            for name, param in self.params.items():
                param.show(getattr(entry.transform, name))
            self.native.set(entry.data.medium)
        self._enable_controls()
        self.draw_markers()  # lines may follow, and regions belong to, the selected spectrum

    def add_fitted_model(self, source, result):
        """Add a grid fit result, drawn over *source* as that spectrum is shown."""
        mode = fit_mode(source.data)
        try:
            entry = open_entry(None, color=next_color(list(self.entries.values())),
                               grid_model=model_reference(result, mode), transform=fitted_transform(result, mode),
                               grid_config=self.grid_config)
        except (OSError, ValueError, KeyError) as exc:
            messagebox.showerror("Grid model", f"Cannot load {result.get('model_name', 'the model')}: {exc}")
            return None
        # The fit matched the file as read; repeat the source's display shift, scale and offset.
        fitted, shown = entry.transform, source.transform
        fitted.redshift = (1 + fitted.redshift)*(1 + shown.redshift) - 1
        fitted.log_scale += shown.log_scale
        fitted.offset = shown.offset
        source_row = next(row for row, value in self.entries.items() if value is source)
        row = self.add_entry(entry, select=False)
        self.tree.selection_set(source_row)
        self.update_labels()
        self._enable_controls()
        return row

    def to_display(self, entry, values):
        """File wavelengths of *entry* where they are drawn: its velocity, the shown convention."""
        vacuum = air_to_vacuum(values) if entry.data.medium == "air" else values
        shifted = [value*(1 + entry.transform.redshift) for value in vacuum]
        return [float(value) for value in (vacuum_to_air(shifted) if self.medium.get() == "air" else shifted)]

    def from_display(self, entry, values):
        """Plotted wavelengths in *entry*'s file wavelengths: the inverse of to_display."""
        vacuum = air_to_vacuum(values) if self.medium.get() == "air" else values
        rest = [value/(1 + entry.transform.redshift) for value in vacuum]
        return [float(value) for value in (vacuum_to_air(rest) if entry.data.medium == "air" else rest)]

    def measurement_band(self):
        """The measurement chosen in the measurement window, as a purple band."""
        entry, measurement = self.highlight
        if entry is None or entry not in self.entries.values() or measurement not in entry.measurements:
            return []
        low, high = self.to_display(entry, [measurement["low"], measurement["high"]])
        return [{"label": "", "min": low, "max": high, "color": "#9467bd", "alpha": 0.2}]

    def region_bands(self):
        """Amber windows and red exclusions of the selected spectrum, where they are drawn."""
        _, entry = self.selected()
        if entry is None or not entry.regions or not self.show_regions.get():
            return []
        bands = []
        for key, color, alpha in (("windows", "#e8a33d", 0.22), ("exclusions", "#d9534f", 0.18)):
            for row in parse_region_rows(entry.regions.get(key, "")):
                low, high = self.to_display(entry, [row["min"], row["max"]])
                bands.append({"label": row["label"], "min": low, "max": high, "color": color, "alpha": alpha})
        return bands

    def view_range(self, entry):
        """The plotted wavelength range in *entry*'s file wavelengths (before its shift)."""
        return [value for value in self.from_display(entry, self.plot.limits()[0]) if math.isfinite(value)]

    def fit_tab_height(self):
        """Size the notebook to the shown tab; by default it takes the tallest one."""
        tab = self.root.nametowidget(self.tabs.select())
        self.tabs.update_idletasks()
        self.tabs.configure(height=tab.winfo_reqheight())

    def _enable_controls(self):
        self.fit_panel.show(self.selected()[1])
        self.fit_tab_height()  # the Fit tab hides its E(B−V) row for normalized spectra
        state = "!disabled" if self.selected()[0] else "disabled"
        self._show_swatch()
        for widget in (self.remove_button, self.color_button, self.info_button, self.normalize_button,
                       self.native_box):
            widget.state([state])
        if self.native_box.instate(["!disabled"]):
            self.native_box.state(["readonly"])
        if self.spectrum_menu is not None:
            for index in range(self.spectrum_menu.index("end") + 1):
                if self.spectrum_menu.type(index) == "command":
                    self.spectrum_menu.entryconfigure(index, state="normal" if self.selected()[0] else "disabled")

    # Transforms ----------------------------------------------------------
    def set_param(self, name, value):
        row, _ = self.selected()
        rows = list(self.entries) if self.apply_all.get() else [row] if row else []
        for target in rows:
            setattr(self.entries[target].transform, name, value)
            self._draw(target)
        if name == "redshift":  # lines may follow it; regions move with it
            self.draw_markers()
        else:
            self.draw_overlays()  # fitted profiles are drawn as their spectrum

    def reset_transform(self):
        row, _ = self.selected()
        rows = list(self.entries) if self.apply_all.get() else [row] if row else []
        for target in rows:
            self.entries[target].transform = DisplayTransform()
            self._draw(target)
        self._select()

    def _draw(self, row):
        entry = self.entries[row]
        try:
            x, y = entry.display.evaluate(entry.transform, medium=self.medium.get(),
                                          normalize=self.normalize.get())
        except ValueError as exc:
            self.info.config(text=str(exc))
            return
        self.plot.set_series(row, x, y, color=entry.color, label=entry.name, visible=entry.visible)

    def update_labels(self):
        """Axis labels for the shown spectra (all of them if none is shown)."""
        shown = [e for e in self.entries.values() if e.visible] or list(self.entries.values())
        if self.normalize.get():
            flux = "Flux / median"
        elif shown and all(e.data.flux_mode == "normalized" for e in shown):
            flux = "Normalized flux"
        else:
            flux = "F_λ (erg s⁻¹ cm⁻² Å⁻¹)"
        self.plot.set_labels(self.medium.get(), flux)

    def redraw_all(self):
        self.update_labels()
        for row in self.entries:
            self._draw(row)
        self.draw_markers()

    # View ----------------------------------------------------------------
    def set_scales(self):
        self.plot.set_scales(self.log_x.get(), self.log_y.get())
        self.plot.reset_view()

    def set_legend(self):
        self.plot.legend_on = self.legend.get()
        self.plot.update_legend()

    def set_grid(self):
        self.plot.set_grid(self.grid.get())

    def edit_custom_lines(self):
        from .custom_lines import CustomLinesWindow

        if self.custom_window is not None and self.custom_window.exists():
            self.custom_window.top.lift()
        else:
            self.custom_window = CustomLinesWindow(self.root, self.custom_lines, self.custom_medium,
                                                   self.set_custom_lines)
        return self.custom_window

    def set_custom_lines(self, text, medium):
        self.custom_lines, self.custom_medium = text, medium
        if parse_custom_lines(text, medium)[0]:
            self.groups["custom"].set(True)  # entering lines means showing them
        self.draw_markers()

    def draw_markers(self):
        _, entry = self.selected()
        redshift = entry.transform.redshift if self.follow.get() and entry is not None else 0.0
        medium = self.medium.get()
        colors = line_groups()
        custom = parse_custom_lines(self.custom_lines, self.custom_medium)[0] if self.groups["custom"].get() else ()
        lines = [{"label": line["label"], "wavelength": line["wavelength"], "color": colors[line["group"]]["color"]}
                 for line in reference_lines(medium, redshift, custom)
                 if line["group"] in self.groups and self.groups[line["group"]].get()]
        bands = ((telluric_bands(medium) if self.tellurics.get() else []) + self.region_bands()
                 + self.measurement_band())
        self.plot.set_markers(lines, bands)
        self.draw_overlays()

    # Zoom to --------------------------------------------------------------
    OPTICAL = (3800.0, 7500.0)

    def zoom_menu(self, master) -> tk.Menu:
        menu = tk.Menu(master, tearoff=False)
        menu.configure(postcommand=lambda: self.fill_zoom_menu(menu))
        return menu

    def zoom_lines(self):
        """Every catalog and custom line at its marker position, by group."""
        _, entry = self.selected()
        redshift = entry.transform.redshift if self.follow.get() and entry is not None else 0.0
        custom = parse_custom_lines(self.custom_lines, self.custom_medium)[0]
        groups = {}
        for line in reference_lines(self.medium.get(), redshift, custom):
            groups.setdefault(line["group"], []).append(line)
        return groups

    def fill_zoom_menu(self, menu) -> None:
        """Whole spectrum, the optical range, and one submenu per line group;
        entries outside the shown spectra are disabled."""
        for index in range(menu.index("end") + 1 if menu.index("end") is not None else 0):
            if menu.type(index) == "cascade":
                menu.nametowidget(menu.entrycget(index, "menu")).destroy()
        menu.delete(0, "end")
        coverage = self.plot.coverage()

        def state(low, high):
            return "normal" if coverage and high >= coverage[0] and low <= coverage[1] else "disabled"

        menu.add_command(label="Whole spectrum", state="normal" if coverage else "disabled",
                         command=lambda: self.plot.zoom_to(*coverage))
        menu.add_command(label="Optical (3800–7500 Å)", state=state(*self.OPTICAL),
                         command=lambda: self.plot.zoom_to(*self.OPTICAL))
        menu.add_separator()
        _, entry = self.selected()
        windows = parse_region_rows((entry.regions or {}).get("windows", "")) if entry is not None else []
        if windows:  # exact bounds, drawn with the spectrum's velocity and the shown convention
            submenu = tk.Menu(menu, tearoff=False)
            for row in windows:
                low, high = self.to_display(entry, [row["min"], row["max"]])
                submenu.add_command(label=f"{row['label']} · {row['min']:g}–{row['max']:g} Å", state=state(low, high),
                                    command=lambda low=low, high=high: self.plot.zoom_to(low, high))
            menu.add_cascade(label="Diagnostic windows", menu=submenu)
        lines = self.zoom_lines()
        for name, info in line_groups().items():
            if not lines.get(name):
                continue
            submenu = tk.Menu(menu, tearoff=False)
            for line in sorted(lines[name], key=lambda row: row["wavelength"]):
                center = line["wavelength"]
                submenu.add_command(label=f"{line['label']} · {center:.1f} Å", state=state(center, center),
                                    command=lambda center=center: self.zoom_to_line(center))
            menu.add_cascade(label=info["label"], menu=submenu)

    def zoom_line_width(self) -> float | None:
        """The line window width in Å, or None if the box does not hold a positive number."""
        try:
            width = float(self.zoom_width.get())
        except ValueError:
            return None
        return width if math.isfinite(width) and width > 0 else None

    def zoom_to_line(self, center: float) -> bool:
        """A window of the chosen width centred on *center*; False for an invalid width."""
        width = self.zoom_line_width()
        if width is None:
            self.root.bell()
            return False
        self.plot.zoom_to(max(center - width/2, 1.0), center + width/2)
        return True

    def _cursor(self, x, y):
        self.cursor.config(text=f"λ = {x:,.2f} Å    flux = {y:.4g}")

    # Sessions ------------------------------------------------------------
    def current_view(self) -> ViewSettings:
        xlim, ylim = self.plot.limits()
        return ViewSettings(medium=self.medium.get(), log_x=self.log_x.get(), log_y=self.log_y.get(),
                            normalize=self.normalize.get(), legend=self.legend.get(), grid=self.grid.get(),
                            line_groups=[name for name, var in self.groups.items() if var.get()],
                            lines_follow_selected=self.follow.get(), tellurics=self.tellurics.get(),
                            custom_lines=self.custom_lines, custom_lines_medium=self.custom_medium,
                            zoom_width=self.zoom_line_width() or 300.0, xlim=xlim, ylim=ylim)

    def save_session(self, path=None):
        if path is None:
            path = filedialog.asksaveasfilename(title="Save session", defaultextension=".json",
                                                filetypes=SESSION_TYPES)
        if path:
            entries = [self.entries[row] for row in self.tree.get_children()]
            save_session(path, entries, self.current_view())

    def open_session(self, path=None):
        if path is None:
            path = filedialog.askopenfilename(title="Open session", filetypes=SESSION_TYPES)
        if not path:
            return
        try:
            rows, view = read_session(path)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            messagebox.showerror("Session", f"Cannot open {path}: {exc}")
            return
        self.close_all()
        self.medium.set(view.medium)
        self.log_x.set(view.log_x); self.log_y.set(view.log_y)
        self.normalize.set(view.normalize); self.legend.set(view.legend); self.grid.set(view.grid)
        for name, var in self.groups.items():
            var.set(name in view.line_groups)
        self.follow.set(view.lines_follow_selected); self.tellurics.set(view.tellurics)
        self.custom_lines, self.custom_medium = view.custom_lines, view.custom_lines_medium
        self.zoom_width.set(f"{view.zoom_width:g}")
        if self.custom_window is not None and self.custom_window.exists():
            self.custom_window.close()  # it shows the previous list
        self.plot.legend_on = view.legend
        self.plot.set_grid(view.grid)
        self.plot.set_scales(view.log_x, view.log_y)
        errors = []
        for item in rows:
            try:
                entry = open_entry(item["path"], color=item["color"], medium=item["medium"],
                                   visible=item["visible"], transform=item["transform"],
                                   grid_model=item["grid_model"], fit=item["fit"], grid_config=self.grid_config,
                                   regions=item["regions"], continuum=item["continuum"],
                                   measurements=item["measurements"])
            except Exception as exc:
                errors.append(f"{item['path']}: {exc}")
                continue
            self.add_entry(entry, select=False)
        children = self.tree.get_children()
        if children:
            self.tree.selection_set(children[0])
        self.redraw_all()
        if view.xlim and view.ylim:
            self.plot.set_limits(view.xlim, view.ylim)
        else:
            self.plot.reset_view()
        self._enable_controls()
        self._measurements_changed()
        if errors:
            messagebox.showwarning("Session", "Some spectra could not be opened:\n" + "\n".join(errors))


def bring_to_front(root: tk.Tk) -> None:
    """A Tk window started from a terminal opens behind it on macOS."""
    root.lift()
    root.attributes("-topmost", True)
    root.after(300, lambda: root.attributes("-topmost", False))
    root.focus_force()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="View and compare spectra (CMFGEN obs_fin/OBSFLUX, FITS, "
                                                 "VOTable, text).")
    parser.add_argument("files", nargs="*", help="Spectra to open")
    parser.add_argument("--session", help="Session file to open instead")
    parser.add_argument("--fit-pool-size", type=int, default=0,
                        help="Processes for grid fits (default: one per CPU; 1 fits in the viewer process)")
    args = parser.parse_args(argv)
    from .macos import set_app_name

    set_app_name(APP_NAME)  # before Tk starts; the macOS menu bar would show "python3"
    root = tk.Tk(className="CmfgenSpectra")
    app = SpectrumApp(root, fit_pool_size=args.fit_pool_size)
    bring_to_front(root)
    if args.session:
        root.after_idle(lambda: app.open_session(args.session))
    elif args.files:
        root.after_idle(lambda: app.open_files(args.files))
    root.mainloop()
    return 0
