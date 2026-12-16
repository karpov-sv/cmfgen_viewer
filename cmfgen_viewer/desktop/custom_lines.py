"""Editor window for the custom reference lines.

One wavelength and an optional label per row, as in the web viewer's custom
line box; edits apply as they are typed.
"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..spectra.line_catalog import parse_custom_lines

PLACEHOLDER = "# One wavelength and an optional label per line, e.g.\n# 5006.84 [O III]\n"


class CustomLinesWindow:
    """*on_change(text, medium)* runs after every edit."""

    def __init__(self, master, text: str, medium: str, on_change):
        self.on_change = on_change
        self.top = tk.Toplevel(master)
        self.top.title("Custom spectral lines")
        self.top.geometry("420x360")
        frame = ttk.Frame(self.top, padding=8)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="One wavelength (Å) and an optional label per line. Blank lines and # comments "
                              "are ignored.", wraplength=400, justify="left").pack(anchor="w")
        row = ttk.Frame(frame)
        row.pack(anchor="w", pady=4)
        ttk.Label(row, text="Wavelengths are in").pack(side="left")
        self.medium = tk.StringVar(value=medium)
        for value in ("air", "vacuum"):
            ttk.Radiobutton(row, text=value, value=value, variable=self.medium,
                            command=self._changed).pack(side="left")
        box = ttk.Frame(frame)
        box.pack(fill="both", expand=True)
        self.text = tk.Text(box, height=10, width=40, wrap="none", undo=True, font="TkFixedFont")
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        self.text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="left", fill="y")
        self.text.insert("1.0", text or PLACEHOLDER)
        self.text.edit_modified(False)
        self.text.bind("<<Modified>>", self._modified)
        self.status = ttk.Label(frame)
        self.status.pack(anchor="w", pady=(4, 0))
        buttons = ttk.Frame(frame)
        buttons.pack(fill="x", pady=(4, 0))
        ttk.Button(buttons, text="Clear", command=self.clear).pack(side="left")
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        self.top.bind("<Escape>", lambda e: self.close())
        self._update_status()
        self.text.focus_set()

    def get(self) -> str:
        return self.text.get("1.0", "end-1c")

    def clear(self):
        self.text.delete("1.0", "end")

    def close(self):
        self.top.destroy()

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())

    def _modified(self, event=None):
        if self.text.edit_modified():
            self.text.edit_modified(False)
            self._changed()

    def _changed(self):
        self._update_status()
        self.on_change(self.get(), self.medium.get())

    def _update_status(self):
        lines, invalid = parse_custom_lines(self.get(), self.medium.get())
        text = f"{len(lines)} custom line(s)."
        if invalid:
            text += " Ignored rows: " + ", ".join(map(str, invalid[:10])) + ("…" if len(invalid) > 10 else "")
        self.status.config(text=text, foreground="#b00020" if invalid else "")
