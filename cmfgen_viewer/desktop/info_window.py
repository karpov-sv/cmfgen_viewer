"""A window describing one spectrum file, with FITS headers when present."""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk

from ..spectra.spectrum_info import fits_headers, header_card_parts, is_fits, spectrum_summary

# Header colours; plain numbers keep the default text colour so they read in
# light and dark appearance alike.
CARD_COLORS = {"keyword": "#2f62b0", "equals": "#8c8c8c", "string": "#2e7d32",
               "comment": "#178a99", "commentary": "#178a99"}


class InfoWindow:
    """Summary tab, plus one tab per FITS HDU header. Copy puts a tab on the clipboard."""

    def __init__(self, master: tk.Misc, spectrum):
        self.top = tk.Toplevel(master)
        self.top.title(f"Info: {spectrum.name}")
        self.top.geometry("780x560")
        self.texts = {}  # tab widget name -> plain text for copying
        self.text_widgets = []
        # The aqua theme pads notebook panes by 18 px inside a 9 px pane border;
        # -6 leaves a 3 px gap (-9 would cover the border, 0 leaves 9 px). The
        # top stays at 0: a negative value there clips the tab bar.
        ttk.Style(self.top).configure("Info.TNotebook", padding=(-6, 0, -6, -6))
        self.notebook = ttk.Notebook(self.top, style="Info.TNotebook")
        self.notebook.pack(fill="both", expand=True, padx=4, pady=(4, 2))

        rows = spectrum_summary(spectrum)
        summary = ttk.Frame(self.notebook)
        tree = ttk.Treeview(summary, columns=("value",), show="tree")
        tree.column("#0", width=190, stretch=False)
        tree.column("value", width=560)
        for label, value in rows:
            tree.insert("", "end", text=label, values=(value,))
        tree.pack(fill="both", expand=True)
        self.add_tab(summary, "Summary", "\n".join(f"{label}: {value}" for label, value in rows))

        if is_fits(spectrum.path):
            try:
                headers = fits_headers(spectrum.path)
            except (OSError, ValueError) as exc:
                headers = [("Header", f"Cannot read the FITS header: {exc}")]
            for label, text in headers:
                self.add_tab(self._text_tab(text, highlight=True), label, text)

        buttons = ttk.Frame(self.top)
        buttons.pack(fill="x", padx=4, pady=(0, 4))
        ttk.Button(buttons, text="Close", command=self.top.destroy).pack(side="right")
        ttk.Button(buttons, text="Copy tab", command=self.copy).pack(side="right", padx=4)
        self.top.bind("<Escape>", lambda e: self.top.destroy())

    def _text_tab(self, text, *, highlight=False):
        frame = ttk.Frame(self.notebook)
        widget = tk.Text(frame, wrap="none", font="TkFixedFont", height=20)
        if highlight:  # FITS cards: keyword, =, value, / comment
            for kind, color in CARD_COLORS.items():
                widget.tag_configure(kind, foreground=color)
            for number, line in enumerate(text.splitlines()):
                if number:
                    widget.insert("end", "\n")
                for piece, kind in header_card_parts(line):
                    widget.insert("end", piece, (kind,) if kind in CARD_COLORS else ())
        else:
            widget.insert("1.0", text)
        widget.configure(state="disabled")  # read-only; selection still works
        vertical = ttk.Scrollbar(frame, orient="vertical", command=widget.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=widget.xview)
        widget.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        widget.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.text_widgets.append(widget)
        return frame

    def add_tab(self, frame, label, text):
        self.notebook.add(frame, text=label)
        self.texts[str(frame)] = text

    def copy(self):
        text = self.texts.get(self.notebook.select(), "")
        self.top.clipboard_clear()
        self.top.clipboard_append(text)
