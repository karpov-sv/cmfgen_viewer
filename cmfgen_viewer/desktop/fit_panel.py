"""The Fit tab: search an imported model grid for the selected spectrum.

The search runs in a background thread through the web viewer's grid-search
job (`spectra.spectrum_grid_fit`); this tab polls its `JobStore` from the Tk
event loop. The last fit of each spectrum, settings and best results, is kept
on its `SpectrumEntry` and so saved in sessions.
"""

from __future__ import annotations

import math
import threading
import tkinter as tk
from tkinter import ttk

from ..core.job_store import JobStore
from ..spectra.constants import LIGHT_SPEED_KM_PER_S
from ..spectra.fit_regions import parse_fit_regions
from ..spectra.spectrum_grid_fit import (available_grids, create_fit_job, default_fit_bounds, fit_mode,
                                         grid_params_label, reduced_chi2, run_fit_job, session_result)
from .regions_window import region_summary
from .widgets import Tooltip

# name, label, factor from the fitter's unit to the shown one, absolute fits only
BOUND_ROWS = (("redshift", "Velocity (km/s)", LIGHT_SPEED_KM_PER_S, False),
              ("broadening_km_s", "Broadening σ (km/s)", 1.0, False),
              ("ebv", "E(B−V)", 1.0, True))
POLL_MS = 200


def _number(text: str) -> float | None:
    text = text.strip()
    if not text:
        return None
    value = float(text)
    if not math.isfinite(value):
        raise ValueError(f"Not a finite number: {text}")
    return value


class FitPanel(ttk.Frame):
    """*view_range(entry)* gives the plotted range in the entry's file wavelengths;
    *on_add(entry, result)* adds a fitted model to the plot; *on_regions(entry)*
    runs when the entry's diagnostic regions are edited."""

    def __init__(self, master, *, view_range, on_add, pool_size: int = 0, grid_config: dict | None = None,
                 on_regions=None):
        super().__init__(master, padding=6)
        self.view_range, self.on_add, self.pool_size = view_range, on_add, pool_size
        self.on_regions = on_regions or (lambda entry: None)
        self.regions_window = None
        self.grid_config = grid_config or {}
        self.store = JobStore(max_jobs=8)
        self.entry = None  # the spectrum shown in the tab
        self.job = None  # (job id, entry, settings) of the running search
        self.grids = {}  # mode -> [(source, label, count)]
        self.results = []
        self.stale = False  # shown spectrum changed while the tab was hidden
        self.columnconfigure(1, weight=1)
        self.bind("<Map>", lambda e: self._refresh() if self.stale else None)

        self.target = ttk.Label(self, text="Select a spectrum to fit.", wraplength=320)
        self.target.grid(row=0, column=0, columnspan=3, sticky="w", pady=(0, 4))
        ttk.Label(self, text="Grid").grid(row=1, column=0, sticky="w")
        self.grid_var = tk.StringVar()
        self.grid_box = ttk.Combobox(self, textvariable=self.grid_var, state="readonly", width=20)
        self.grid_box.grid(row=1, column=1, columnspan=2, sticky="ew", pady=1)
        self.grid_box.bind("<<ComboboxSelected>>", lambda e: self._grid_changed())
        ttk.Label(self, text="Model names").grid(row=2, column=0, sticky="w")
        self.pattern = ttk.Entry(self)
        self.pattern.grid(row=2, column=1, columnspan=2, sticky="ew", pady=1)

        bounds = ttk.LabelFrame(self, text="Fitted parameters (min, max)", padding=4)
        bounds.grid(row=3, column=0, columnspan=3, sticky="ew", pady=4)
        bounds.columnconfigure(0, weight=1)
        self.bounds = {}
        for row, (name, label, _, _) in enumerate(BOUND_ROWS):
            widgets = (ttk.Label(bounds, text=label), ttk.Entry(bounds, width=9), ttk.Entry(bounds, width=9))
            for column, widget in enumerate(widgets):
                widget.grid(row=row, column=column, sticky="w" if column == 0 else "e", padx=(0, 2), pady=1)
            self.bounds[name] = widgets

        ttk.Label(self, text="Wavelengths (Å)").grid(row=4, column=0, sticky="w")
        span = ttk.Frame(self)
        span.grid(row=4, column=1, columnspan=2, sticky="ew")
        self.lam_min, self.lam_max = ttk.Entry(span, width=7), ttk.Entry(span, width=7)
        self.lam_min.pack(side="left")
        ttk.Label(span, text="–").pack(side="left")
        self.lam_max.pack(side="left")
        self.use_view = ttk.Button(span, text="View", width=5, command=self._use_view)
        self.use_view.pack(side="left", padx=(4, 0))
        hint = "Empty fields use the defaults and the whole spectrum."
        for widget in (bounds, self.lam_min, self.lam_max):
            Tooltip(widget, hint)
        ttk.Label(self, text="Regions").grid(row=5, column=0, sticky="w", pady=(2, 0))
        self.regions_summary = ttk.Label(self)
        self.regions_summary.grid(row=5, column=1, sticky="w", pady=(2, 0))
        self.regions_button = ttk.Button(self, text="Edit…", width=6, command=self.edit_regions)
        self.regions_button.grid(row=5, column=2, sticky="e", pady=(2, 0))
        Tooltip(self.regions_button, "Diagnostic windows and exclusions for the fit")

        buttons = ttk.Frame(self)
        buttons.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(6, 2))
        self.fit_button = ttk.Button(buttons, text="Fit", command=self.start)
        self.fit_button.pack(side="left")
        self.cancel_button = ttk.Button(buttons, text="Cancel", command=self.cancel)
        self.cancel_button.pack(side="left")
        self.progress = ttk.Progressbar(buttons, mode="determinate", length=120)
        self.progress.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.status = ttk.Label(self, wraplength=320)
        self.status.grid(row=7, column=0, columnspan=3, sticky="w")

        frame = ttk.Frame(self)
        frame.grid(row=8, column=0, columnspan=3, sticky="nsew", pady=(4, 0))
        self.tree = ttk.Treeview(frame, columns=("chi2", "v", "sigma"), height=7, selectmode="browse")
        for column, text, width in (("#0", "Model", 170), ("chi2", "χ²/dof", 60), ("v", "v", 50),
                                    ("sigma", "σ", 45)):
            self.tree.heading(column, text=text)
            self.tree.column(column, width=width, anchor="w" if column == "#0" else "e", stretch=column == "#0")
        scroll = ttk.Scrollbar(frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._result_selected())
        self.tree.bind("<Double-1>", lambda e: self.add_selected())
        self.details = ttk.Label(self, wraplength=320, justify="left")
        self.details.grid(row=9, column=0, columnspan=3, sticky="w", pady=(2, 0))
        self.add_button = ttk.Button(self, text="Add to plot", command=self.add_selected)
        self.add_button.grid(row=10, column=0, sticky="w", pady=(2, 0))
        self._update_state()

    # Showing a spectrum ----------------------------------------------------
    def show(self, entry, *, force: bool = False) -> None:
        """Show the settings and last results of *entry* (None clears the tab).

        While the tab is hidden this only records *entry*: listing the grids
        reads their indexes, which should not delay opening spectra.
        """
        if entry is self.entry and not force and not self.stale:
            return
        self.entry = entry
        self.stale = not self.winfo_ismapped()
        if not self.stale:
            self._refresh()

    def _refresh(self) -> None:
        self.stale = False
        entry = self.entry
        if self.regions_window is not None and self.regions_window.exists() and self.regions_window.entry is not entry:
            self.regions_window.close()  # it edits another spectrum
        self.regions_summary.config(text=region_summary(entry.regions) if entry and not entry.grid_model else "")
        if entry is None or entry.grid_model:
            self.target.config(text="Select an observed spectrum to fit." if entry else "Select a spectrum to fit.")
            self._show_results([])
            self._update_state()
            return
        mode = fit_mode(entry.data)
        kind = "absolute flux" if mode == "both" else "normalized flux"
        self.target.config(text=f"Fit {entry.name} ({kind})")
        if mode not in self.grids:
            self.grids[mode] = available_grids(mode, self.grid_config)
        self.grid_box["values"] = [f"{label} ({count} models)" for _, label, count in self.grids[mode]]
        settings = (entry.fit or {}).get("settings") or {}
        sources = [source for source, _, _ in self.grids[mode]]
        source = settings.get("source")
        if source not in sources:
            current = self._source(mode)
            source = current if current in sources else (sources[0] if sources else None)
        if source:
            self.grid_box.current(sources.index(source))
        else:
            self.grid_var.set("")
        for name, (label, low, high) in self.bounds.items():
            absolute_only = dict((n, a) for n, _, _, a in BOUND_ROWS)[name]
            for widget in (label, low, high):
                widget.grid() if mode == "both" or not absolute_only else widget.grid_remove()
        if settings:
            self.pattern.delete(0, "end")
            self.pattern.insert(0, settings.get("pattern", ""))
            self._fill_bounds(settings.get("bounds") or {})
            window = settings.get("wavelength_range")
            self._set_range(window or ("", ""))
        elif source:
            self._fill_bounds(default_fit_bounds(mode, source))
        self._show_results((entry.fit or {}).get("results") or [], entry.fit)
        self._update_state()

    def _source(self, mode=None):
        grids = self.grids.get(mode or (fit_mode(self.entry.data) if self.entry else ""), [])
        index = self.grid_box.current()
        return grids[index][0] if 0 <= index < len(grids) else None

    def _grid_changed(self):
        if self.entry is not None:
            self._fill_bounds(default_fit_bounds(fit_mode(self.entry.data), self._source()))

    def _fill_bounds(self, bounds):
        for name, label, factor, _ in BOUND_ROWS:
            values = bounds.get(name)
            for widget, value in zip(self.bounds[name][1:], values or ("", "")):
                widget.delete(0, "end")
                widget.insert(0, f"{value*factor:g}" if isinstance(value, int | float) else "")

    def _set_range(self, values):
        for widget, value in zip((self.lam_min, self.lam_max), values):
            widget.delete(0, "end")
            widget.insert(0, f"{value:.2f}" if isinstance(value, int | float) else "")

    def _use_view(self):
        if self.entry is not None:
            self._set_range(self.view_range(self.entry))

    # Running a search --------------------------------------------------------
    def settings(self) -> dict:
        """The search settings in the fitter's units; ValueError on bad input."""
        mode = fit_mode(self.entry.data)
        source = self._source(mode)
        if source is None:
            raise ValueError("No installed grid has models for this kind of spectrum.")
        bounds = default_fit_bounds(mode, source)
        for name, label, factor, _ in BOUND_ROWS:
            if name not in bounds:
                continue
            low, high = (_number(widget.get()) for widget in self.bounds[name][1:])
            low = bounds[name][0] if low is None else low/factor
            high = bounds[name][1] if high is None else high/factor
            if low > high:
                raise ValueError(f"{label}: the minimum is larger than the maximum")
            bounds[name] = (low, high)
        window = [_number(self.lam_min.get()), _number(self.lam_max.get())]
        x = self.entry.data.wavelength
        if window == [None, None]:
            window = None
        else:
            window = [x[0] if window[0] is None else window[0], x[-1] if window[1] is None else window[1]]
            if window[0] >= window[1]:
                raise ValueError("The wavelength range is empty")
        return {"source": source, "mode": mode, "pattern": self.pattern.get().strip(),
                "bounds": {name: list(pair) for name, pair in bounds.items()}, "wavelength_range": window}

    def edit_regions(self):
        from .regions_window import RegionsWindow

        if self.entry is None or self.entry.grid_model:
            return None
        if self.regions_window is not None and self.regions_window.exists():
            self.regions_window.top.lift()
        else:
            self.regions_window = RegionsWindow(self, self.entry, self._regions_changed, self.view_range)
        return self.regions_window

    def _regions_changed(self, entry):
        if entry is self.entry:
            self.regions_summary.config(text=region_summary(entry.regions))
        self.on_regions(entry)

    def start(self) -> None:
        if self.entry is None or self.job is not None:
            return
        try:
            settings = self.settings()
            texts = dict(self.entry.regions or {})
            regions = parse_fit_regions(texts.get("windows", ""), texts.get("exclusions", ""))
        except ValueError as exc:
            self.status.config(text=str(exc))
            return
        entry = self.entry
        settings["regions"] = texts
        kwargs = dict(source=settings["source"], bounds={k: tuple(v) for k, v in settings["bounds"].items()},
                      wavelength_range=tuple(settings["wavelength_range"]) if settings["wavelength_range"] else None,
                      pattern=settings["pattern"],
                      regions=regions if regions["windows"] or regions["exclusions"] else None)
        job_id = create_fit_job(self.store, entry.data, **kwargs)
        self.job = (job_id, entry, settings)
        threading.Thread(target=run_fit_job, args=(self.store, job_id, entry.data),
                         kwargs={**kwargs, "pool_size": self.pool_size, "config": self.grid_config},
                         daemon=True).start()
        self.progress["value"] = 0
        self.status.config(text="Finding candidate models…")
        self._update_state()
        self.after(POLL_MS, self.poll)

    def cancel(self) -> None:
        if self.job is not None:
            self.store.request_cancel(self.job[0])
            self.status.config(text="Canceling…")

    def poll(self) -> None:
        if self.job is None:
            return
        job_id, entry, settings = self.job
        snapshot = self.store.snapshot(job_id) or {"status": "failed", "error": "The search job was lost."}
        total, processed = int(snapshot.get("total") or 0), int(snapshot.get("processed") or 0)
        if snapshot["status"] == "running":
            if total:
                self.progress["value"] = 100*processed/total
                best = snapshot.get("best_so_far") or {}
                text = f"{entry.name}: {processed} of {total} models"
                self.status.config(text=text + (f", best so far {best['model_name']}" if best else ""))
            self.after(POLL_MS, self.poll)
            return
        self.job = None
        result = snapshot.get("result") or {}
        entry.fit = {"settings": settings, "status": snapshot["status"], "error": snapshot.get("error", ""),
                     "processed": processed, "total": total,
                     "elapsed_seconds": float(result.get("elapsed_seconds") or 0.0),
                     "results": [session_result(item, settings["source"]) for item in result.get("top_models") or []]}
        self.progress["value"] = 100 if snapshot["status"] == "completed" else self.progress["value"]
        if entry is self.entry:
            self._show_results(entry.fit["results"], entry.fit)
        else:
            self.status.config(text=f"Fit of {entry.name} finished: {self._summary(entry.fit)}")
        self._update_state()

    @staticmethod
    def _summary(fit) -> str:
        if fit["status"] == "failed":
            return fit.get("error") or "failed"
        text = f"{fit['processed']} of {fit['total']} models in {fit['elapsed_seconds']:.1f} s"
        return text + (" (canceled)" if fit["status"] == "canceled" else "")

    # Results -----------------------------------------------------------------
    def _show_results(self, results, fit=None) -> None:
        self.results = list(results)
        self.tree.delete(*self.tree.get_children())
        for index, item in enumerate(self.results):
            chi2 = reduced_chi2(item)
            params = item.get("fit_params") or {}
            self.tree.insert("", "end", iid=str(index), text=item.get("model_name", ""), values=(
                f"{chi2:.3g}" if chi2 is not None else f"{item.get('rmse', math.nan):.3g}",
                f"{float(params.get('redshift', 0.0))*LIGHT_SPEED_KM_PER_S:.0f}",
                f"{float(params.get('broadening_km_s', 0.0)):.0f}"))
        if self.job is None:
            self.status.config(text=self._summary(fit) if fit else "")
        if self.results:
            self.tree.selection_set("0")
        self._result_selected()

    def selected_result(self):
        selection = self.tree.selection()
        return self.results[int(selection[0])] if selection else None

    def _result_selected(self):
        item = self.selected_result()
        if item is None:
            self.details.config(text="")
        else:
            params = item.get("fit_params") or {}
            lines = [grid_params_label(item) or item.get("model_path", "")]
            if self.entry is not None and fit_mode(self.entry.data) == "both":
                # CMFGEN fits a distance to the models' 1 kpc flux; imported grids a free factor.
                scale = (f"distance {float(params['distance_kpc']):.3g} kpc" if "normalization" not in params
                         else f"flux factor {float(params['normalization']):.3g}")
                lines.append(f"E(B−V) {float(params.get('ebv', 0.0)):.3f}, {scale}")
            # Per-window sums of squared weighted residuals, as the web viewer's diagnostic scores.
            for score in item.get("window_scores") or []:
                lines.append(f"{score['label']}: {score['points']} px, Σr² {score['chi2']:.4g}, "
                             f"mean {score['mean_square_residual']:.3g}")
            self.details.config(text="\n".join(lines))
        self._update_state()

    def add_selected(self) -> None:
        item = self.selected_result()
        if item is not None and self.entry is not None:
            self.on_add(self.entry, item)

    def _update_state(self):
        fittable = self.entry is not None and not self.entry.grid_model
        running = self.job is not None
        self.fit_button.state(["!disabled" if fittable and not running and self.grid_box["values"] else "disabled"])
        self.cancel_button.state(["!disabled" if running else "disabled"])
        self.add_button.state(["!disabled" if self.selected_result() is not None else "disabled"])
        self.use_view.state(["!disabled" if fittable else "disabled"])
        self.regions_button.state(["!disabled" if fittable else "disabled"])
