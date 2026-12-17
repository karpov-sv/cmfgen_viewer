"""Matplotlib (TkAgg) plot of overlaid spectra.

Each series keeps its full transformed arrays; the canvas shows only the
visible range reduced to min/max pairs per pixel column. One extra view
width is reduced on each side so panning shows data before the refresh.
Mouse: wheel zooms around the cursor; toolbar pan/zoom as usual, and Home
fits the visible spectra. Line and band overlays never affect the range:
they are added as plain artists, outside the axes' data limits. A tool can
take dragging over to select wavelength ranges (`set_span_callback`).
"""

from __future__ import annotations

import time
import tkinter as tk

import numpy as np
from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg, NavigationToolbar2Tk
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from matplotlib.ticker import LogFormatter, ScalarFormatter
from matplotlib.transforms import blended_transform_factory

from ..spectra.display import minmax_reduce


class _PlainLogFormatter(LogFormatter):
    """Matplotlib's choice of which log ticks to label, written as 5000, not 5×10³."""

    def __call__(self, x, pos=None):
        return f"{x:.15g}" if super().__call__(x, pos) else ""


def _plain_wavelength_axis(axis) -> None:
    """Plain decimal wavelengths: no scientific notation and no offset."""
    if axis.get_scale() == "log":
        axis.set_major_formatter(_PlainLogFormatter(labelOnlyBase=False))
        # Label some minor ticks up to three decades, and all below one; the
        # default stops at one decade, leaving 900-45000 Å with two labels.
        axis.set_minor_formatter(_PlainLogFormatter(labelOnlyBase=False, minor_thresholds=(3, 1)))
    else:
        formatter = ScalarFormatter(useOffset=False)
        formatter.set_scientific(False)
        axis.set_major_formatter(formatter)


class _Toolbar(NavigationToolbar2Tk):
    """Home fits the visible spectra instead of returning to the first view."""

    def __init__(self, canvas, master, on_home):
        self.on_home = on_home
        super().__init__(canvas, master, pack_toolbar=False)

    def home(self, *args):
        self.push_current()  # Back returns to the view before Home
        self.on_home()
        self.push_current()


class SpectrumPlot:
    def __init__(self, master: tk.Misc, *, on_cursor=None, on_drawn=None):
        self.on_cursor, self.on_drawn = on_cursor, on_drawn
        self.figure = Figure(dpi=100)
        self.figure.subplots_adjust(left=0.08, right=0.98, top=0.97, bottom=0.08)
        self.ax = self.figure.add_subplot()
        self.grid_on = True
        self.ax.grid(alpha=0.2)
        _plain_wavelength_axis(self.ax.xaxis)
        # Limits always come from reset_view/fit_flux: series hold reduced
        # data, so matplotlib's own autoscaling would see the wrong extent.
        self.ax.set_autoscale_on(False)
        self.canvas = FigureCanvasTkAgg(self.figure, master=master)
        self.toolbar = _Toolbar(self.canvas, master, self.reset_view)
        self.toolbar.pack(side="top", fill="x")
        self.toolbar.zoom()  # start in zoom-to-rectangle mode
        self.canvas.get_tk_widget().pack(side="top", fill="both", expand=True)
        self.artists, self.full, self.markers = {}, {}, []
        self.marker_spec = ([], [])
        self.legend_on, self.pending, self.draw_started = True, False, None
        self.span, self.curves = None, []
        self.set_labels("vacuum", "F_λ (erg s⁻¹ cm⁻² Å⁻¹)")
        self.ax.callbacks.connect("xlim_changed", lambda ax: self.schedule_refresh())
        self.canvas.mpl_connect("scroll_event", self._scroll)
        self.canvas.mpl_connect("button_press_event", self._press)
        self.canvas.mpl_connect("motion_notify_event", self._motion)
        self.canvas.mpl_connect("draw_event", self._drawn)

    # Series --------------------------------------------------------------
    def set_series(self, key, x, y, *, color: str, label: str, visible: bool) -> None:
        artist = self.artists.get(key)
        if artist is None:
            (artist,) = self.ax.plot([], [], lw=0.8)
            self.artists[key] = artist
        # A legend rebuild is needed only when what it shows has changed.
        changed = (artist.get_color(), artist.get_label(), artist.get_visible()) != (color, label, visible)
        artist.set(color=color, label=label, visible=visible)
        self.full[key] = (x, y)
        self.refresh([key])
        if changed:
            self.update_legend()

    def remove_series(self, key) -> None:
        artist = self.artists.pop(key, None)
        if artist is not None:
            artist.remove()
        self.full.pop(key, None)
        self.update_legend()

    def set_visible(self, key, visible: bool) -> None:
        self.artists[key].set_visible(visible)
        self.update_legend()

    # View ----------------------------------------------------------------
    def set_labels(self, medium: str, flux: str) -> None:
        self.ax.set_xlabel(f"Wavelength, {medium} (Å)")
        self.ax.set_ylabel(flux)
        self.request_draw()

    def set_scales(self, log_x: bool, log_y: bool) -> None:
        self.ax.set_xscale("log" if log_x else "linear")
        self.ax.set_yscale("log" if log_y else "linear")
        _plain_wavelength_axis(self.ax.xaxis)  # set_xscale resets the formatters
        self.set_grid(self.grid_on)

    def set_grid(self, on: bool) -> None:
        self.grid_on = on
        if on:
            self.ax.grid(True, alpha=0.2)
        else:
            self.ax.grid(False)
        self.request_draw()

    def update_legend(self) -> None:
        visible = [a for a in self.artists.values() if a.get_visible()]
        if self.legend_on and visible:
            self.ax.legend(handles=visible, loc="upper right", fontsize=8)
        elif self.ax.get_legend():
            self.ax.get_legend().remove()
        self.request_draw()

    def _visible_data(self):
        return [self.full[key] for key, artist in self.artists.items() if artist.get_visible()]

    def _flux_range(self, xmin=None, xmax=None):
        positive = self.ax.get_yscale() == "log"
        lows, highs = [], []
        for x, y in self._visible_data():
            if xmin is not None:
                y = y[(x >= xmin) & (x <= xmax)]
            y = y[np.isfinite(y) & (y > 0)] if positive else y[np.isfinite(y)]
            if y.size:
                lows.append(y.min()); highs.append(y.max())
        if not lows:
            return None
        lo, hi = min(lows), max(highs)
        if positive:
            pad = (hi/lo)**0.04 if hi > lo else 2.0
            return lo/pad, hi*pad
        pad = 0.04*(hi - lo) or abs(hi)*0.1 or 1.0
        return lo - pad, hi + pad

    def reset_view(self) -> None:
        data = self._visible_data()
        if data:
            positive = self.ax.get_xscale() == "log"
            lows = [x[x > 0][0] if positive else x[0] for x, _ in data if x.size and (not positive or np.any(x > 0))]
            highs = [x[-1] for x, _ in data if x.size]
            if lows:
                self.ax.set_xlim(min(lows), max(highs))
            limits = self._flux_range()
            if limits:
                self.ax.set_ylim(*limits)
        self.schedule_refresh()

    def fit_flux(self) -> None:
        """Rescale flux to the data inside the current wavelength range."""
        limits = self._flux_range(*self.ax.get_xlim())
        if limits:
            self.ax.set_ylim(*limits)
            self.request_draw()

    def coverage(self):
        """The wavelength span of the visible spectra, or None."""
        data = [x for x, _ in self._visible_data() if x.size]
        return (float(min(x[0] for x in data)), float(max(x[-1] for x in data))) if data else None

    def zoom_to(self, xmin: float, xmax: float) -> None:
        """Show a wavelength range with the flux axis fitted to it; Back returns."""
        self.toolbar.push_current()
        self.ax.set_xlim(xmin, xmax)
        limits = self._flux_range(xmin, xmax)
        if limits:
            self.ax.set_ylim(*limits)
        self.schedule_refresh()
        self.toolbar.push_current()

    def limits(self):
        return list(map(float, self.ax.get_xlim())), list(map(float, self.ax.get_ylim()))

    def set_limits(self, xlim, ylim) -> None:
        self.ax.set_xlim(*xlim)
        self.ax.set_ylim(*ylim)
        self.schedule_refresh()

    def set_curves(self, curves) -> None:
        """Extra curves (dicts with x, y, color and optionally ls, lw), such as
        fitted profiles: drawn whole, outside the data limits and the legend."""
        for artist in self.curves:
            artist.remove()
        self.curves = [self.ax.add_artist(Line2D(curve["x"], curve["y"], color=curve["color"],
                                                 ls=curve.get("ls", "-"), lw=curve.get("lw", 1.2)))
                       for curve in curves]
        self.request_draw()

    def set_markers(self, lines, bands) -> None:
        """lines: dicts with label, wavelength, color; bands: label, min, max and
        optionally color and alpha (telluric blue by default)."""
        self.marker_spec = (list(lines), list(bands))
        self._place_markers()
        self.request_draw()

    def _place_markers(self) -> None:
        """Draw only overlays near the visible range.

        Labels far outside the axes can land millions of pixels away, which
        FreeType refuses to rasterize; skipping them is also cheaper.
        """
        for artist in self.markers:
            artist.remove()
        self.markers = []
        lines, bands = self.marker_spec
        xmin, xmax = sorted(self.ax.get_xlim())
        span = xmax - xmin
        lo, hi = xmin - span, xmax + span
        lines = [line for line in lines if lo <= line["wavelength"] <= hi]
        bands = [band for band in bands if band["max"] >= lo and band["min"] <= hi]
        transform = blended_transform_factory(self.ax.transData, self.ax.transAxes)
        for band in bands:
            # add_artist, unlike axvspan/axvline, leaves the data limits alone.
            self.markers.append(self.ax.add_artist(Rectangle(
                (band["min"], 0), band["max"] - band["min"], 1, transform=transform,
                color=band.get("color", "#4d8fa8"), alpha=band.get("alpha", 0.12), lw=0)))
        for line in lines:
            self.markers.append(self.ax.add_artist(Line2D(
                [line["wavelength"]]*2, [0, 1], transform=transform, color=line["color"], ls="--", lw=0.7)))
            self.markers.append(self.ax.text(line["wavelength"], 0.985, line["label"], transform=transform,
                                             rotation=90, va="top", ha="right", fontsize=8,
                                             color=line["color"], clip_on=True))

    # Drawing -------------------------------------------------------------
    def schedule_refresh(self) -> None:
        if not self.pending:
            self.pending = True
            self.canvas.get_tk_widget().after_idle(self.refresh)

    def refresh(self, keys=None) -> None:
        """Re-reduce series to the visible range, three view widths wide."""
        self.pending = False
        xmin, xmax = self.ax.get_xlim()
        if self.ax.get_xscale() == "log" and xmin > 0:
            span = xmax/xmin
            xmin, xmax = xmin/span, xmax*span
        else:
            span = xmax - xmin
            xmin, xmax = xmin - span, xmax + span
        bins = 3*max(200, self.canvas.get_tk_widget().winfo_width())
        for key in (self.full if keys is None else keys):
            self.artists[key].set_data(*minmax_reduce(*self.full[key], xmin, xmax, bins))
        if keys is None:  # the view changed
            self._place_markers()
        self.request_draw()

    def request_draw(self) -> None:
        if self.draw_started is None:
            self.draw_started = time.perf_counter()
        self.canvas.draw_idle()

    def _drawn(self, event) -> None:
        if self.draw_started is not None and self.on_drawn:
            self.on_drawn(1e3*(time.perf_counter() - self.draw_started))
        self.draw_started = None

    def _scroll(self, event) -> None:
        if event.inaxes is not self.ax or event.xdata is None:
            return
        factor = 1/1.25 if event.button == "up" else 1.25
        for get, set_, log, center in ((self.ax.get_xlim, self.ax.set_xlim, self.ax.get_xscale() == "log", event.xdata),
                                       (self.ax.get_ylim, self.ax.set_ylim, self.ax.get_yscale() == "log", event.ydata)):
            lo, hi = get()
            if log and lo > 0 and center > 0:
                lo, hi, c = np.log10([lo, hi, center])
                set_(10**(c - (c - lo)*factor), 10**(c + (hi - c)*factor))
            else:
                set_(center - (center - lo)*factor, center + (hi - center)*factor)
        self.request_draw()

    def set_span_callback(self, callback, color: str = "#2ca02c") -> None:
        """Dragging selects a wavelength range, *callback(low, high)*, instead of
        zooming; None returns dragging to the zoom tool."""
        if self.span is not None:
            self.span.set_active(False)
            self.span.disconnect_events()
            self.span = None
        mode = self.toolbar.mode.name
        if callback is None:
            if mode == "NONE":
                self.toolbar.zoom()
            return
        from matplotlib.widgets import SpanSelector

        # The toolbar's zoom and pan hold the canvas lock, which the selector respects.
        if mode == "ZOOM":
            self.toolbar.zoom()
        elif mode == "PAN":
            self.toolbar.pan()
        self.span = SpanSelector(self.ax, lambda low, high: callback(low, high) if high > low else None,
                                 "horizontal", useblit=True, props={"facecolor": color, "alpha": 0.25})

    def _press(self, event) -> None:
        # A double click inside the axes acts like the Home button.
        if event.dblclick and event.button == 1 and event.inaxes is self.ax:
            self.toolbar.home()

    def _motion(self, event) -> None:
        if self.on_cursor and event.inaxes is self.ax and event.xdata is not None:
            self.on_cursor(event.xdata, event.ydata)
