"""Window for opening model spectra straight from an imported grid.

Pick a grid and a flux kind, filter the models by name and sort them by any
parameter, then open one or several rows as spectra.
"""

from __future__ import annotations

import fnmatch
import tkinter as tk
from tkinter import ttk

from ..spectra.spectrum_grid_fit import available_grids, grid_models, model_columns, model_values

MODES = (("both", "Absolute flux"), ("normalized", "Normalized"))


def name_matches(name: str, pattern: str) -> bool:
    """Case-insensitive; *pattern* may use * ? [] wildcards and matches anywhere in *name*."""
    return fnmatch.fnmatchcase(name.lower(), f"*{pattern.strip().lower()}*")


def _format(value) -> str:
    return f"{value:g}" if isinstance(value, int | float) and not isinstance(value, bool) else str(value)


class GridBrowser:
    """*on_open(models, mode)* opens the chosen grid models."""

    def __init__(self, master, on_open, *, grid_config: dict | None = None):
        self.on_open, self.config = on_open, grid_config or {}
        self.grids = {mode: available_grids(mode, self.config) for mode, _ in MODES}
        self.sources = list(dict.fromkeys(source for grids in self.grids.values() for source, _, _ in grids))
        labels = {source: label for grids in self.grids.values() for source, label, _ in grids}
        self.models, self.shown, self.columns, self.sort = [], [], [], (None, False)
        self._cache = {}

        self.top = tk.Toplevel(master)
        self.top.title("Open from model grid")
        self.top.geometry("760x520")
        frame = ttk.Frame(self.top, padding=8)
        frame.pack(fill="both", expand=True)
        row = ttk.Frame(frame)
        row.pack(fill="x")
        ttk.Label(row, text="Grid").pack(side="left")
        self.grid_box = ttk.Combobox(row, values=[labels[s] for s in self.sources], state="readonly", width=26)
        self.grid_box.pack(side="left", padx=(4, 12))
        self.grid_box.bind("<<ComboboxSelected>>", lambda e: self.load())
        self.mode = tk.StringVar(value="both")
        self.mode_buttons = {}
        for mode, text in MODES:
            button = ttk.Radiobutton(row, text=text, value=mode, variable=self.mode, command=self.load)
            button.pack(side="left")
            self.mode_buttons[mode] = button
        ttk.Label(row, text="Name").pack(side="left", padx=(12, 4))
        self.pattern = tk.StringVar()
        entry = ttk.Entry(row, textvariable=self.pattern, width=14)
        entry.pack(side="left", fill="x", expand=True)
        self.pattern.trace_add("write", lambda *a: self.refresh())

        table = ttk.Frame(frame)
        table.pack(fill="both", expand=True, pady=6)
        self.tree = ttk.Treeview(table, selectmode="extended")
        scroll = ttk.Scrollbar(table, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.tree.bind("<Double-1>", lambda e: self.open_selected())
        self.tree.bind("<Return>", lambda e: self.open_selected())
        self.tree.bind("<<TreeviewSelect>>", lambda e: self._update_state())

        bottom = ttk.Frame(frame)
        bottom.pack(fill="x")
        self.status = ttk.Label(bottom)
        self.status.pack(side="left")
        ttk.Button(bottom, text="Close", command=self.close).pack(side="right")
        self.open_button = ttk.Button(bottom, text="Open", command=self.open_selected)
        self.open_button.pack(side="right", padx=4)
        self.top.bind("<Escape>", lambda e: self.close())
        if self.sources:
            self.grid_box.current(0)
            self.load()
        else:
            self.status.config(text="No imported grid is installed under data/.")
        self._update_state()
        entry.focus_set()

    def source(self):
        index = self.grid_box.current()
        return self.sources[index] if 0 <= index < len(self.sources) else None

    def load(self):
        """List the models of the chosen grid and flux kind."""
        source = self.source()
        if source is None:
            return
        offered = {mode for mode, grids in self.grids.items() if any(s == source for s, _, _ in grids)}
        for mode, button in self.mode_buttons.items():
            button.state(["!disabled" if mode in offered else "disabled"])
        if self.mode.get() not in offered:
            self.mode.set(next(mode for mode, _ in MODES if mode in offered))
        key = (source, self.mode.get())
        if key not in self._cache:
            models, error = grid_models(source, self.mode.get(), self.config)
            self._cache[key] = (models, error)
        self.models, error = self._cache[key]
        self.columns = model_columns(self.models)
        self.sort = (None, False)
        self.tree["columns"] = [key for key, _ in self.columns]
        self.tree.heading("#0", text="Model", command=lambda: self.sort_by(None))
        self.tree.column("#0", width=300, stretch=True)
        for column, label in self.columns:
            self.tree.heading(column, text=label, command=lambda c=column: self.sort_by(c))
            self.tree.column(column, width=70, anchor="e", stretch=False)
        self.refresh(error)

    def sort_by(self, column):
        """Sort by a column; a second click on it reverses the order."""
        current, reverse = self.sort
        self.sort = (column, not reverse if column == current else False)
        self.refresh()

    def refresh(self, error=None):
        pattern = self.pattern.get()
        shown = [m for m in self.models if not pattern.strip() or name_matches(str(m.get("model_name", "")), pattern)]
        column, reverse = self.sort
        if column is None:
            shown.sort(key=lambda m: str(m.get("model_name", "")).lower(), reverse=reverse)
        else:
            def key(model):
                value = model_values(model).get(column)
                missing = value is None
                number = isinstance(value, int | float) and not isinstance(value, bool)
                return (missing, 0 if number else 1, value if number else str(value or ""))
            shown.sort(key=key, reverse=reverse)
        self.shown = shown
        self.tree.delete(*self.tree.get_children())
        for index, model in enumerate(shown):
            values = model_values(model)
            self.tree.insert("", "end", iid=str(index), text=model.get("model_name", ""),
                             values=[_format(values.get(key, "")) for key, _ in self.columns])
        self.status.config(text=error or f"{len(shown)} of {len(self.models)} models")
        self._update_state()

    def selected(self) -> list[dict]:
        return [self.shown[int(iid)] for iid in self.tree.selection()]

    def open_selected(self):
        models = self.selected()
        if models:
            self.on_open(models, self.mode.get())

    def close(self):
        self.top.destroy()

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())

    def _update_state(self):
        self.open_button.state(["!disabled" if self.tree.selection() else "disabled"])
