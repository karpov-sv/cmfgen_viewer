"""The desktop viewer's menu bar, keyboard shortcuts and Help windows.

The View and Lines menus use the same Tk variables as the side panel, so a
change in either place shows in both. On macOS the About and Quit entries go
to the application menu and shortcuts use the Command key; elsewhere they use
Control, and About sits in the Help menu. The guide opens from the Help menu:
on macOS through the entry the system adds there ("<app> Help").
"""

from __future__ import annotations

import platform
import sys
import tkinter as tk
from tkinter import messagebox

from ..core.locations import CHECKOUT_ROOT, DOCS_DIR
from ..spectra.line_catalog import line_groups

APP_NAME = "CMFGEN Spectra"
MAC = sys.platform == "darwin"
GUIDE = DOCS_DIR/"spectrum-viewer.md"
MOUSE_AND_KEYS = """\
Plot
  Mouse wheel: zoom around the pointer
  Drag (zoom mode, the default): zoom to a rectangle
  Double click: fit the visible spectra (as Home and View → Reset view)
  Toolbar arrows: previous and next views

Spectrum list
  Double click: show or hide a spectrum
  Delete or Backspace: remove the selected spectrum

Shortcuts ({key} is the {key_name} key)
  {key}O  open spectra        {key}G  open from a model grid
  {key}S  save the session    {key}I  information about the file
  {key}R  reset the view      {key}L  edit custom lines
  {key}M  measure lines       {key}Q  quit

While the line measurement window is open, dragging on the plot measures
the selected spectrum instead of zooming."""


def shortcut(key: str) -> tuple[str, str]:
    """The accelerator text shown in a menu and the event to bind."""
    return (f"Command-{key.upper()}", f"<Command-{key}>") if MAC else (f"Ctrl+{key.upper()}", f"<Control-{key}>")


def build_menus(app) -> tk.Menu:
    root = app.root
    bar = tk.Menu(root, tearoff=False)
    bindings = {}

    def command(menu, label, action, key=None, **options):
        if key:
            accelerator, event = shortcut(key)
            options["accelerator"] = accelerator
            bindings[event] = action
        menu.add_command(label=label, command=action, **options)

    if MAC:
        application = tk.Menu(bar, name="apple", tearoff=False)  # the menu named after the app
        application.add_command(label=f"About {APP_NAME}", command=lambda: show_about(root))
        application.add_separator()
        bar.add_cascade(menu=application)
        root.createcommand("tkAboutDialog", lambda: show_about(root))
        root.createcommand("tk::mac::Quit", root.destroy)
        # macOS adds "<app> Help" to the Help menu; it calls this hook, or else the
        # system help viewer, which has nothing for a script and reports an error.
        root.createcommand("tk::mac::ShowHelp", lambda: open_guide(app))

    files = tk.Menu(bar, tearoff=False)
    command(files, "Open spectra…", app.open_files, "o")
    command(files, "Open from model grid…", app.open_grid_browser, "g")
    files.add_separator()
    command(files, "Open session…", app.open_session)
    command(files, "Save session…", app.save_session, "s")
    files.add_separator()
    command(files, "Close all spectra", app.close_all)
    if not MAC:
        files.add_separator()
        command(files, "Quit", root.destroy, "q")
    bar.add_cascade(label="File", menu=files)

    spectrum = tk.Menu(bar, tearoff=False)
    command(spectrum, "Show or hide", app.toggle_selected)
    command(spectrum, "Colour…", app.choose_color)
    command(spectrum, "Information…", app.show_info, "i")
    command(spectrum, "Reset transform", app.reset_transform)
    command(spectrum, "Normalize continuum…", app.open_normalize)
    command(spectrum, "Measure lines…", app.open_measure, "m")
    spectrum.add_separator()
    command(spectrum, "Remove", app.remove)
    bar.add_cascade(label="Spectrum", menu=spectrum)
    app.spectrum_menu = spectrum

    view = tk.Menu(bar, tearoff=False)
    for value in ("air", "vacuum"):
        view.add_radiobutton(label=f"Wavelengths in {value}", value=value, variable=app.medium,
                             command=app.redraw_all)
    view.add_separator()
    view.add_checkbutton(label="Log wavelength", variable=app.log_x, command=app.set_scales)
    view.add_checkbutton(label="Log flux", variable=app.log_y, command=app.set_scales)
    view.add_checkbutton(label="Divide each spectrum by its median", variable=app.normalize,
                         command=app.redraw_all)
    view.add_checkbutton(label="Legend", variable=app.legend, command=app.set_legend)
    view.add_checkbutton(label="Grid", variable=app.grid, command=app.set_grid)
    view.add_separator()
    command(view, "Reset view", app.plot.reset_view, "r")
    command(view, "Fit flux to view", app.plot.fit_flux)
    view.add_cascade(label="Zoom to", menu=app.zoom_menu(view))
    bar.add_cascade(label="View", menu=view)

    lines = tk.Menu(bar, tearoff=False)
    for name, info in line_groups().items():
        lines.add_checkbutton(label=info["label"], variable=app.groups[name], command=app.draw_markers)
    lines.add_checkbutton(label="Telluric bands", variable=app.tellurics, command=app.draw_markers)
    lines.add_checkbutton(label="Shift with the selected spectrum's velocity", variable=app.follow,
                          command=app.draw_markers)
    lines.add_separator()
    command(lines, "Edit custom lines…", app.edit_custom_lines, "l")
    bar.add_cascade(label="Lines", menu=lines)

    help_menu = tk.Menu(bar, name="help", tearoff=False)
    if not MAC:  # on macOS the automatic "<app> Help" entry opens the guide
        command(help_menu, "Desktop viewer guide", lambda: open_guide(app))
    command(help_menu, "Mouse and keyboard", lambda: show_mouse_and_keys(root))
    if not MAC:
        help_menu.add_separator()
        command(help_menu, f"About {APP_NAME}", lambda: show_about(root))
    bar.add_cascade(label="Help", menu=help_menu)

    root.config(menu=bar)
    for event, action in bindings.items():
        root.bind_all(event, lambda e, action=action: (action(), "break")[1])
    return bar


def show_about(root) -> None:
    import matplotlib
    import numpy

    messagebox.showinfo(f"About {APP_NAME}", APP_NAME, parent=root, detail=(
        "Views and compares CMFGEN model spectra, observed spectra and imported model grids, "
        "with line overlays and grid fitting.\n\n"
        f"Part of cmfgen_viewer ({CHECKOUT_ROOT}).\n\n"
        f"Python {platform.python_version()}, Tk {root.tk.call('info', 'patchlevel')}, "
        f"matplotlib {matplotlib.__version__}, NumPy {numpy.__version__}"))


def show_mouse_and_keys(root) -> None:
    text = MOUSE_AND_KEYS.format(key="⌘" if MAC else "Ctrl+", key_name="Command" if MAC else "Control")
    messagebox.showinfo("Mouse and keyboard", "Mouse and keyboard", parent=root, detail=text)


def open_guide(app):
    """The guide in a help window, at its desktop section; one window at a time."""
    from .help_window import HelpWindow

    window = getattr(app, "help_window", None)
    if window is not None and window.exists():
        window.top.lift()
        window.scroll_to("desktop-viewer")
    else:
        app.help_window = HelpWindow(app.root, GUIDE, "desktop-viewer")
    return app.help_window
