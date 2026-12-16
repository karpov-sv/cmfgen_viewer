"""The desktop help window: Markdown guides rendered into a Tk Text widget."""
import pytest

from cmfgen_viewer.desktop.help_window import resolve_link
from test_desktop_viewer import app  # noqa: F401  (the Tk app fixture)

GUIDE = """# Guide

Intro with **bold**, *italic*, `code` and a [section link](#usage).

## Usage

- first item
- second with [another guide](other.md#part)
    1. nested one
    2. nested two

```
code block line
```

| Key | Meaning |
| --- | --- |
| a | the first letter |
| longer key | a much longer explanation that wraps |

See [the web](https://example.org) and [the runner](/documentation/runner).
"""


def test_links_resolve_to_anchors_guides_or_urls(tmp_path):
    (tmp_path/"other.md").write_text("# Other\n")
    (tmp_path/"runner.md").write_text("# Runner\n")
    current = tmp_path/"guide.md"
    assert resolve_link("#usage", current, tmp_path) == ("anchor", "usage")
    assert resolve_link("other.md#part", current, tmp_path) == ("doc", ((tmp_path/"other.md").resolve(), "part"))
    assert resolve_link("/documentation/runner", current, tmp_path) == ("doc", (tmp_path/"runner.md", None))
    assert resolve_link("https://example.org", current, tmp_path) == ("url", "https://example.org")
    assert resolve_link("missing.md", current, tmp_path) == ("url", "missing.md")


@pytest.mark.desktop
def test_help_window_renders_navigates_and_finds(app, tmp_path, monkeypatch):
    from cmfgen_viewer.desktop import help_window, menus

    (tmp_path/"guide.md").write_text(GUIDE)
    (tmp_path/"other.md").write_text("# Other guide\n\n## Part\n\nText.\n")
    monkeypatch.setattr(help_window, "DOCS_DIR", tmp_path)
    window = help_window.HelpWindow(app.root, tmp_path/"guide.md", "usage")
    window.top.attributes("-alpha", 0.0)
    app.root.update()
    text = window.text
    content = text.get("1.0", "end")
    assert "**" not in content and "```" not in content and "|" not in content
    assert "• first item" in content and "1. nested one" in content
    assert [(level, title) for level, title, _ in window.headings] == [(1, "Guide"), (2, "Usage")]
    assert window.toc.get_children() == ("guide",) and window.toc.get_children("guide") == ("usage",)

    def tags_at(fragment):
        return set(text.tag_names(text.search(fragment, "1.0")))

    assert {"bold"} <= tags_at("bold") and {"italic"} <= tags_at("italic") and {"code"} <= tags_at("code ")
    assert "pre" in tags_at("code block line") and "h2" in tags_at("Usage")
    assert "list2" in tags_at("nested one") and any(t.startswith("table-") for t in tags_at("longer key"))
    assert "bold" in tags_at("Meaning")  # table header
    assert text.cget("state") == "disabled"
    # Links: in-page anchors scroll, guides open with Back, web links go to the browser.
    opened = []
    monkeypatch.setattr(help_window.webbrowser, "open", opened.append)
    window.follow("https://example.org")
    assert opened == ["https://example.org"]
    window.follow("other.md#part")
    assert window.path == (tmp_path/"other.md").resolve() and window.back_button.instate(["!disabled"])
    window.back()
    assert window.path == tmp_path/"guide.md" and window.back_button.instate(["disabled"])
    window.find_var.set("NESTED")
    assert window.found.cget("text") == "2 matches" and len(text.tag_ranges("found")) == 4
    window.find_var.set("absent")
    assert window.found.cget("text") == "not found"
    window.close()
    # The Help menu opens the real guide at its desktop section, one window at a time.
    guide = menus.open_guide(app)
    guide.top.attributes("-alpha", 0.0)
    assert menus.open_guide(app) is guide and "desktop-viewer" in guide.text.mark_names()
    assert any(title == "Desktop viewer" for _, title, _ in guide.headings)
    if menus.MAC:  # the Help menu entry macOS adds calls this hook
        guide.close()
        app.root.tk.call("tk::mac::ShowHelp")
        assert app.help_window.exists() and app.help_window is not guide
