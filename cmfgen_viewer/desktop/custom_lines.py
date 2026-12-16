"""Editor window for the custom reference lines.

One wavelength and an optional label per row, as in the web viewer's custom
line box; edits apply as they are typed. Lists are saved as plain text in the
same format, with the wavelength convention in a `# wavelengths: air` comment
that the line parser ignores, so a saved file can also be pasted in the web
viewer.
"""

from __future__ import annotations

import re
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..spectra.line_catalog import parse_custom_lines
from ..spectra.wavelengths import normalize_wavelength_medium

PLACEHOLDER = "# One wavelength and an optional label per line, e.g.\n# 5006.84 [O III]\n"
LIST_TYPES = [("Line lists", "*.txt *.dat *.lines"), ("All files", "*")]
_MEDIUM_COMMENT = re.compile(r"^#\s*(?:wavelengths|medium)\s*[:=]\s*(air|vacuum)\s*$", re.IGNORECASE)


def line_list_file(text: str, medium: str) -> str:
    """File contents: the convention comment, then the list without any older one."""
    rows = [row for row in text.splitlines() if not _MEDIUM_COMMENT.match(row.strip())]
    body = "\n".join(rows).strip("\n")
    return f"# wavelengths: {normalize_wavelength_medium(medium)}\n" + (body + "\n" if body else "")


def read_line_list(contents: str) -> tuple[str, str | None]:
    """The list text without its convention comment, and that convention if stated."""
    medium, rows = None, []
    for row in contents.splitlines():
        match = _MEDIUM_COMMENT.match(row.strip())
        if match:
            medium = medium or match.group(1).lower()
        else:
            rows.append(row)
    return "\n".join(rows).strip("\n") + ("\n" if rows else ""), medium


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
        ttk.Button(buttons, text="Load…", command=self.load).pack(side="left")
        ttk.Button(buttons, text="Save…", command=self.save).pack(side="left")
        ttk.Button(buttons, text="Clear", command=self.clear).pack(side="left", padx=(8, 0))
        ttk.Button(buttons, text="Close", command=self.close).pack(side="right")
        self.top.bind("<Escape>", lambda e: self.close())
        self._update_status()
        self.text.focus_set()

    def get(self) -> str:
        return self.text.get("1.0", "end-1c")

    def clear(self):
        self.text.delete("1.0", "end")

    def load(self, path=None):
        """Replace the list with a file's (undo restores it)."""
        if path is None:
            path = filedialog.askopenfilename(parent=self.top, title="Load line list", filetypes=LIST_TYPES)
        if not path:
            return
        try:
            text, medium = read_line_list(Path(path).read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError) as exc:
            messagebox.showerror("Line list", f"Cannot read {path}: {exc}", parent=self.top)
            return
        if medium:
            self.medium.set(medium)
        # One undo step: Tk would otherwise separate the delete from the insert.
        self.text.edit_separator()
        self.text.configure(autoseparators=False)
        self.text.delete("1.0", "end")
        self.text.insert("1.0", text)
        self.text.configure(autoseparators=True)
        self.text.edit_separator()
        self._changed()  # also covers a list identical to the shown one

    def save(self, path=None):
        if path is None:
            path = filedialog.asksaveasfilename(parent=self.top, title="Save line list", defaultextension=".txt",
                                                filetypes=LIST_TYPES)
        if not path:
            return
        try:
            Path(path).write_text(line_list_file(self.get(), self.medium.get()), encoding="utf-8")
        except OSError as exc:
            messagebox.showerror("Line list", f"Cannot write {path}: {exc}", parent=self.top)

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
