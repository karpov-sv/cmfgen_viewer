"""A help window that shows the Markdown guides in doc/ without a browser.

Markdown is converted to HTML with the same extensions as the web viewer's
Documentation pages, then `HelpRenderer` walks that HTML (with the standard
library's html.parser) into a Tk Text widget: headings, emphasis, inline and
block code, nested lists, quotes, rules and tables (tab stops; the last column
wraps under itself). Web links open in the browser, `#section` links scroll,
and links to other guides (`/documentation/<name>` as in the web viewer, or a
relative `.md` path) open in the same window.
"""

from __future__ import annotations

import re
import tkinter as tk
import webbrowser
from html.parser import HTMLParser
from pathlib import Path
from tkinter import font as tkfont
from tkinter import ttk

import markdown

from ..core.locations import DOCS_DIR

EXTENSIONS = ["fenced_code", "tables", "sane_lists", "toc"]
HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 4, "h6": 4}
BLOCKS = {"p", "pre", "ul", "ol", "li", "table", "tr", "blockquote", "hr", *HEADINGS}
LINK_COLOR, CODE_BACKGROUND, MARK_COLOR = "#1a5fb4", "#f2f2f2", "#ffe066"


def markdown_html(source: str) -> str:
    return markdown.markdown(source, extensions=EXTENSIONS)


def resolve_link(href: str, current: Path, docs_dir: Path = DOCS_DIR) -> tuple[str, object]:
    """("anchor", id), ("doc", (path, id or None)) or ("url", href)."""
    if href.startswith("#"):
        return "anchor", href[1:]
    if re.match(r"^[a-z][a-z0-9+.-]*:", href, re.IGNORECASE):
        return "url", href
    target, _, anchor = href.partition("#")
    if target.startswith("/documentation/"):
        path = docs_dir/(target.removeprefix("/documentation/").strip("/") + ".md")
    else:
        path = (current.parent/target).resolve()
    if path.suffix == ".md" and path.is_file():
        return "doc", (path, anchor or None)
    return "url", href


class HelpRenderer(HTMLParser):
    """Inserts rendered HTML into *text*; collects headings as (level, title, mark)."""

    def __init__(self, text: tk.Text, on_link):
        super().__init__(convert_charrefs=True)
        self.text, self.on_link = text, on_link
        self.headings, self.links = [], 0
        self.bold = self.italic = self.code = self.pre = self.quote = 0
        self.link = None
        self.lists = []  # [kind, counter] per open list
        self.heading = None  # level, mark, collected title
        self.table = None  # start index, rows of [cell text widths], header flag
        self.cell_start = "1.0"
        self.at_line_start = True
        self.pending_break = 0

    # Output ---------------------------------------------------------------------
    def _block(self, newlines: int = 2) -> None:
        """Start a new block after *newlines* line ends (none at the very top)."""
        if self.text.index("end-1c") != "1.0":
            self.pending_break = max(self.pending_break, newlines)

    def _flush_break(self) -> None:
        if self.pending_break:
            content = self.text.get("end-3c", "end-1c")
            have = len(content) - len(content.rstrip("\n"))
            self.text.insert("end", "\n"*max(0, self.pending_break - have))
            self.pending_break = 0
            self.at_line_start = True

    def _tags(self) -> tuple[str, ...]:
        tags = []
        if self.heading:
            tags.append(f"h{self.heading[0]}")
        elif self.pre:
            tags.append("pre")
        else:
            style = ("bold" if self.bold or (self.table and self.table[2]) else "") + ("italic" if self.italic else "")
            if self.code:
                tags.append("code")
            elif style:
                tags.append(style)
        if self.lists:
            tags.append(f"list{min(len(self.lists), 4)}")
        if self.quote:
            tags.append("quote")
        if self.link:
            tags.extend(("link", self.link))
        return tuple(tags)

    def _write(self, data: str) -> None:
        if not data:
            return
        self._flush_break()
        self.text.insert("end", data, self._tags())
        self.at_line_start = data.endswith("\n")

    # Parser callbacks -------------------------------------------------------------
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in HEADINGS:
            self._block()
            mark = attrs.get("id") or f"heading-{len(self.headings)}"
            self._flush_break()
            self.text.mark_set(mark, "end-1c")
            self.text.mark_gravity(mark, "left")
            self.heading = (HEADINGS[tag], mark, [])
        elif tag in ("p", "blockquote"):
            if not self.lists or not self.at_line_start:
                self._block(1 if self.lists else 2)
            self.quote += tag == "blockquote"
        elif tag == "pre":
            self._block()
            self.pre += 1
        elif tag in ("ul", "ol"):
            self._block(1 if self.lists else 2)
            self.lists.append([tag, 0])
        elif tag == "li":
            self._block(1)
            kind = self.lists[-1] if self.lists else ["ul", 0]
            kind[1] += 1
            self._write("• " if kind[0] == "ul" else f"{kind[1]}. ")
        elif tag in ("strong", "b"):
            self.bold += 1
        elif tag in ("em", "i"):
            self.italic += 1
        elif tag == "code":
            self.code += 1
        elif tag == "a":
            self.links += 1
            self.link = f"link-{self.links}"
            href = attrs.get("href", "")
            self.text.tag_bind(self.link, "<Button-1>", lambda e, href=href: self.on_link(href))
        elif tag == "hr":
            self._block()
            self._write("—"*30)
            self._block()
        elif tag == "img":
            self._write(attrs.get("alt") or "[image]")
        elif tag == "br":
            self._write("\n")
        elif tag == "table":
            self._block()
            self._flush_break()
            self.table = [self.text.index("end-1c"), [], False]
        elif tag == "tr" and self.table:
            self._block(1)
            self.table[1].append([])
        elif tag in ("th", "td") and self.table:
            self.table[2] = tag == "th"
            if self.table[1] and self.table[1][-1]:
                self._write("\t")
            self.cell_start = self.text.index("end-1c")

    def handle_endtag(self, tag):
        if tag in HEADINGS and self.heading:
            level, mark, title = self.heading
            self.headings.append((level, " ".join("".join(title).split()), mark))
            self.heading = None
            self._block()
        elif tag in ("p", "blockquote"):
            self.quote -= tag == "blockquote"
            self._block(1 if self.lists else 2)
        elif tag == "pre":
            self.pre -= 1
            self._block()
        elif tag in ("ul", "ol"):
            if self.lists:
                self.lists.pop()
            self._block(1 if self.lists else 2)
        elif tag in ("strong", "b"):
            self.bold -= 1
        elif tag in ("em", "i"):
            self.italic -= 1
        elif tag == "code":
            self.code -= 1
        elif tag == "a":
            self.link = None
        elif tag in ("th", "td") and self.table:
            cell = self.text.get(self.cell_start, "end-1c")
            font = self.text.tag_cget("bold", "font") if self.table[2] else self.text.cget("font")
            self.table[1][-1].append(int(self.text.tk.call("font", "measure", font, cell)))
            self.table[2] = False
        elif tag == "table" and self.table:
            self._finish_table()
            self._block()

    def handle_data(self, data):
        if self.heading:
            self.heading[2].append(data)
        if not self.pre:
            data = re.sub(r"\s+", " ", data)
            if self.at_line_start or self.pending_break:
                data = data.lstrip()
        self._write(data)

    def _finish_table(self):
        start, rows, _ = self.table
        self.table = None
        columns = max((len(row) for row in rows), default=0)
        if columns < 2:
            return
        # Every column but the last gets its widest cell, capped; the last wraps.
        widths = [min(400, max((row[i] for row in rows if i < len(row)), default=0)) + 24 for i in range(columns - 1)]
        stops = [sum(widths[:i + 1]) for i in range(columns - 1)]
        name = f"table-{start}"
        self.text.tag_configure(name, tabs=stops, lmargin2=stops[-1], spacing1=2, spacing3=2)
        self.text.tag_add(name, start, "end-1c")


class HelpWindow:
    def __init__(self, master, path: Path, anchor: str | None = None):
        self.top = tk.Toplevel(master)
        self.top.title("Help")
        self.top.geometry("1000x720")
        self.history, self.path = [], None
        bar = ttk.Frame(self.top, padding=(6, 6, 6, 0))
        bar.pack(fill="x")
        self.back_button = ttk.Button(bar, text="◀ Back", command=self.back)
        self.back_button.pack(side="left")
        ttk.Label(bar, text="Find").pack(side="left", padx=(12, 4))
        self.find_var = tk.StringVar()
        find = ttk.Entry(bar, textvariable=self.find_var, width=24)
        find.pack(side="left")
        find.bind("<Return>", lambda e: self.find_next())
        self.find_var.trace_add("write", lambda *a: self.find_next(restart=True))
        self.found = ttk.Label(bar)
        self.found.pack(side="left", padx=6)
        ttk.Button(bar, text="Close", command=self.close).pack(side="right")

        panes = ttk.PanedWindow(self.top, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=6, pady=6)
        toc = ttk.Frame(panes)
        self.toc = ttk.Treeview(toc, show="tree", selectmode="browse")
        self.toc.pack(fill="both", expand=True)
        self.toc.bind("<<TreeviewSelect>>", lambda e: self._toc_selected())
        panes.add(toc, weight=1)
        body = ttk.Frame(panes)
        self.text = tk.Text(body, wrap="word", padx=14, pady=10, borderwidth=0, highlightthickness=0,
                            cursor="arrow", spacing1=1, spacing3=1)
        scroll = ttk.Scrollbar(body, orient="vertical", command=self.text.yview)
        self.text.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.text.pack(side="left", fill="both", expand=True)
        panes.add(body, weight=4)
        self._configure_tags()
        self.top.bind("<Escape>", lambda e: self.close())
        for sequence in ("<Command-f>", "<Control-f>"):
            self.top.bind(sequence, lambda e: (find.focus_set(), find.select_range(0, "end")))
        self.show(path, anchor)

    def _configure_tags(self):
        base = tkfont.nametofont("TkDefaultFont").actual()
        family, size = base["family"], abs(int(base["size"])) or 13
        mono = tkfont.nametofont("TkFixedFont").actual()["family"]
        text = self.text
        text.configure(font=(family, size + 1))
        for level, extra in ((1, 9), (2, 5), (3, 3), (4, 1)):
            text.tag_configure(f"h{level}", font=(family, size + 1 + extra, "bold"), spacing1=6, spacing3=4)
        text.tag_configure("bold", font=(family, size + 1, "bold"))
        text.tag_configure("italic", font=(family, size + 1, "italic"))
        text.tag_configure("bolditalic", font=(family, size + 1, "bold italic"))
        text.tag_configure("code", font=(mono, size), background=CODE_BACKGROUND)
        text.tag_configure("pre", font=(mono, size), background=CODE_BACKGROUND, lmargin1=12, lmargin2=12)
        for depth in range(1, 5):
            text.tag_configure(f"list{depth}", lmargin1=18*depth, lmargin2=18*depth + 14)
        text.tag_configure("quote", lmargin1=24, lmargin2=24, foreground="#555555")
        text.tag_configure("link", foreground=LINK_COLOR, underline=True)
        text.tag_bind("link", "<Enter>", lambda e: text.configure(cursor="pointinghand" if text.tk.call(
            "tk", "windowingsystem") == "aqua" else "hand2"))
        text.tag_bind("link", "<Leave>", lambda e: text.configure(cursor="arrow"))
        text.tag_configure("found", background=MARK_COLOR)
        text.tag_raise("found")

    # Documents -------------------------------------------------------------------
    def show(self, path: Path, anchor: str | None = None, *, remember: bool = True) -> None:
        if remember and self.path is not None:
            self.history.append((self.path, self.text.yview()[0]))
        self.path = Path(path)
        text = self.text
        text.configure(state="normal")
        text.delete("1.0", "end")
        for tag in text.tag_names():
            if tag.startswith(("link-", "table-")):
                text.tag_delete(tag)
        renderer = HelpRenderer(text, self.follow)
        renderer.feed(markdown_html(self.path.read_text(encoding="utf-8", errors="replace")))
        renderer.close()
        text.configure(state="disabled")
        self.headings = renderer.headings
        self.top.title(f"Help — {self.headings[0][1] if self.headings else self.path.stem}")
        self._fill_toc()
        self.back_button.state(["!disabled" if self.history else "disabled"])
        self.find_next(restart=True)
        if anchor:
            self.scroll_to(anchor)
        else:
            text.yview_moveto(0)

    def _fill_toc(self):
        self.toc.delete(*self.toc.get_children())
        parents = {0: ""}
        for level, title, mark in self.headings:
            parent = parents[max(key for key in parents if key < level)]
            self.toc.insert(parent, "end", iid=mark, text=title, open=level < 2)
            parents = {key: value for key, value in parents.items() if key < level}
            parents[level] = mark

    def _toc_selected(self):
        selection = self.toc.selection()
        if selection:
            self.scroll_to(selection[0], select=False)

    def scroll_to(self, mark: str, *, select: bool = True) -> bool:
        if mark not in self.text.mark_names():
            return False
        self.text.yview(mark)
        if select and self.toc.exists(mark):
            self.toc.see(mark)
            self.toc.selection_set(mark)
        return True

    def follow(self, href: str) -> None:
        kind, target = resolve_link(href, self.path)
        if kind == "anchor":
            self.scroll_to(target)
        elif kind == "doc":
            self.show(*target)
        else:
            webbrowser.open(target)

    def back(self):
        if self.history:
            path, position = self.history.pop()
            self.show(path, remember=False)
            self.text.yview_moveto(position)

    # Find ------------------------------------------------------------------------
    def find_next(self, restart: bool = False) -> None:
        text, needle = self.text, self.find_var.get()
        text.tag_remove("found", "1.0", "end")
        if not needle.strip():
            self.found.config(text="")
            return
        count, index = 0, "1.0"
        while True:
            index = text.search(needle, index, "end", nocase=True)
            if not index:
                break
            end = f"{index}+{len(needle)}c"
            text.tag_add("found", index, end)
            count, index = count + 1, end
        if not count:
            self.found.config(text="not found")
            return
        start = "1.0" if restart else text.index("insert")
        match = text.search(needle, start, "end", nocase=True) or text.search(needle, "1.0", "end", nocase=True)
        text.mark_set("insert", f"{match}+{len(needle)}c")
        text.see(match)
        self.found.config(text=f"{count} match{'es' if count != 1 else ''}")

    def close(self):
        self.top.destroy()

    def exists(self) -> bool:
        return bool(self.top.winfo_exists())
