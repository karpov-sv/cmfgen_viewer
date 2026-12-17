"""Desktop spectrum viewer: session files, and the Tk app with its window hidden."""
import json
import subprocess
import sys

import numpy as np
import pytest

from cmfgen_viewer.desktop.session import (PALETTE, ViewSettings, next_color, open_entry, read_session,
                                           save_session)
from cmfgen_viewer.spectra.display import DisplayTransform


def write_text_spectrum(path, start=5000.0, points=400):
    wavelength = start + np.arange(points)*0.5
    flux = 1 - 0.5*np.exp(-0.5*((wavelength - wavelength.mean())/2)**2)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(f"{w} {f}" for w, f in zip(wavelength, flux)) + "\n")
    return path


def test_session_round_trip_and_moved_folder(tmp_path):
    first = write_text_spectrum(tmp_path/"data"/"a.txt")
    second = write_text_spectrum(tmp_path/"data"/"b.txt", start=6000)
    entries = [open_entry(first, color=PALETTE[0], medium="vacuum",
                          transform=DisplayTransform(redshift=0.01, ebv=0.2)),
               open_entry(second, color=PALETTE[1], visible=False)]
    view = ViewSettings(medium="air", log_y=True, line_groups=["hydrogen"], xlim=[5000., 6100.], ylim=[0.4, 1.1])
    session = tmp_path/"data"/"compare.json"
    save_session(session, entries, view)
    rows, restored = read_session(session)
    assert restored == view
    assert [row["path"] for row in rows] == [first.resolve(), second.resolve()]
    assert rows[0]["medium"] == "vacuum" and rows[1]["medium"] == "air"
    assert rows[0]["transform"] == DisplayTransform(redshift=0.01, ebv=0.2) and rows[1]["visible"] is False
    # Moving the folder with its session still finds the spectra.
    moved = tmp_path/"moved"
    (tmp_path/"data").rename(moved)
    rows, _ = read_session(moved/"compare.json")
    assert [row["path"] for row in rows] == [moved/"a.txt", moved/"b.txt"]


def test_invalid_sessions_are_refused(tmp_path):
    path = tmp_path/"bad.json"
    path.write_text(json.dumps({"format": "something else", "version": 1}))
    with pytest.raises(ValueError, match="not a version"):
        read_session(path)
    path.write_text(json.dumps({"format": "cmfgen-spectra-session", "version": 1,
                                "spectra": [{"path": "x", "transform": {"redshift": -2}}]}))
    with pytest.raises(ValueError):
        read_session(path)


def test_normalized_spectra_reopen_from_their_continuum_settings(tmp_path):
    path = write_text_spectrum(tmp_path/"a.txt", points=2000)
    entry = open_entry(path, color=PALETTE[0])
    raw_flux = entry.data.flux.copy()
    entry.set_continuum({"method": "polynomial", "order": 1, "exclusions": "line, 5490, 5510"})
    assert entry.name == "a.txt (normalized)" and entry.data.flux_mode == "normalized"
    assert np.array_equal(entry.raw.flux, raw_flux) and entry.continuum["order"] == 1
    assert np.allclose(entry.display.flux, entry.data.flux)
    # A changed medium keeps the file as read and its continuum.
    vacuum = entry.with_medium("vacuum")
    assert vacuum.raw.medium == vacuum.data.medium == "vacuum" and vacuum.continuum == entry.continuum
    session = tmp_path/"s.json"
    save_session(session, [entry], ViewSettings())
    rows, _ = read_session(session)
    assert rows[0]["continuum"] == entry.continuum
    reopened = open_entry(rows[0]["path"], color=rows[0]["color"], continuum=rows[0]["continuum"])
    assert np.allclose(reopened.data.flux, entry.data.flux)


def test_colors_avoid_those_in_use(tmp_path):
    entry = open_entry(write_text_spectrum(tmp_path/"a.txt"), color=PALETTE[0])
    assert next_color([entry]) == PALETTE[1]


def test_desktop_modules_do_not_load_flask():
    pytest.importorskip("matplotlib")
    pytest.importorskip("tkinter")
    code = ("import sys; import cmfgen_viewer.desktop.app, cmfgen_viewer.desktop.plot_panel, cmfgen_viewer.desktop.info_window, "
            "cmfgen_viewer.desktop.custom_lines, cmfgen_viewer.desktop.grid_browser, "
            "cmfgen_viewer.desktop.menus, cmfgen_viewer.desktop.macos, cmfgen_viewer.desktop.help_window, "
            "cmfgen_viewer.desktop.regions_window, cmfgen_viewer.desktop.widgets, "
            "cmfgen_viewer.desktop.normalize_window, cmfgen_viewer.desktop.measure_window; "
            "assert 'flask' not in sys.modules")
    subprocess.run([sys.executable, "-c", code], check=True)


@pytest.fixture
def app():
    pytest.importorskip("matplotlib")
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"No display for Tk: {exc}")
    # Mapped but transparent, not withdrawn: on macOS, update() hangs in a
    # second withdrawn root once a canvas embeds a frame (the side panel).
    root.attributes("-alpha", 0.0)
    from cmfgen_viewer.desktop.app import SpectrumApp
    application = SpectrumApp(root)
    yield application
    root.destroy()


@pytest.mark.desktop
def test_app_opens_transforms_and_saves_a_session(app, tmp_path, monkeypatch):
    warnings = []
    monkeypatch.setattr("cmfgen_viewer.desktop.app.messagebox.showwarning", lambda *a: warnings.append(a))
    first = write_text_spectrum(tmp_path/"a.txt")
    second = write_text_spectrum(tmp_path/"b.txt", start=5050)
    app.open_files([first, second, tmp_path/"missing.txt"])
    app.root.update()
    assert len(app.entries) == 2 and warnings and "missing.txt" in warnings[0][1]
    row, entry = app.selected()
    assert entry.name == "b.txt"
    # The colour button shows the selected spectrum's colour.
    assert "#%02x%02x%02x" % app.swatch.get(5, 5) == entry.color
    app.params["redshift"]._from_scale(0.01*299792.458)  # velocity control, km/s
    assert entry.transform.redshift == pytest.approx(0.01)
    assert app.params["redshift"].spin.get() == "2997.9"
    # Text uploads are read as air, and the default display is air too.
    assert entry.data.medium == "air" and app.medium.get() == "air"
    assert np.allclose(app.plot.full[row][0], entry.data.wavelength*1.01, rtol=1e-6)
    assert "air" in app.plot.ax.get_xlabel()
    app.medium.set("vacuum"); app.redraw_all()
    assert np.allclose(app.plot.full[row][0], entry.display.vacuum*1.01)
    # Zoomed curves cover the whole visible range.
    app.plot.set_limits([5150, 5200], [0, 2]); app.plot.refresh(); app.root.update()
    shown = app.plot.artists[row].get_xdata()
    assert shown.min() <= 5150 and shown.max() >= 5200
    for var in app.groups.values():
        var.set(True)
    app.tellurics.set(True); app.follow.set(True); app.draw_markers()
    # Overlays near the view are drawn; they never enter the data limits.
    app.plot.set_limits([4850, 4950], [0, 2]); app.plot.refresh(); app.root.update()
    labels = {m.get_text() for m in app.plot.markers if hasattr(m, "get_text")}
    assert "Hβ" in labels and "Hα" not in labels
    assert not np.isfinite(app.plot.ax.dataLim.intervalx).any()
    # Home fits the visible spectra, as Reset view does.
    app.plot.toolbar.home(); app.root.update()
    lo, hi = app.plot.ax.get_xlim()
    data = np.concatenate([x for x, _ in app.plot.full.values()])
    assert lo == pytest.approx(data.min()) and hi == pytest.approx(data.max())
    # The toolbar starts in zoom mode, and a double click also fits the spectra.
    assert app.plot.toolbar.mode.name == "ZOOM"
    app.plot.set_limits([4850, 4950], [0, 2]); app.root.update()
    x, y = app.plot.ax.transData.transform((4900, 1))
    from matplotlib.backend_bases import MouseEvent
    event = MouseEvent("button_press_event", app.plot.canvas, x, y, 1, dblclick=True)
    app.plot.canvas.callbacks.process("button_press_event", event)
    assert app.plot.ax.get_xlim() == pytest.approx((lo, hi))
    app.log_y.set(True); app.set_scales(); app.normalize.set(True); app.redraw_all(); app.root.update()
    session = tmp_path/"s.json"
    app.save_session(session)
    app.close_all()
    assert not app.entries and not app.plot.artists
    app.open_session(session); app.root.update()
    assert [e.name for e in app.entries.values()] == ["a.txt", "b.txt"]
    restored = list(app.entries.values())[1]
    assert restored.transform.redshift == pytest.approx(0.01)
    assert app.log_y.get() and app.normalize.get() and app.medium.get() == "vacuum"
    app.grid.set(False); app.set_grid(); app.save_session(session); app.open_session(session)
    assert app.grid.get() is False and not any(line.get_visible() for line in app.plot.ax.get_xgridlines())
    app.remove(); app.root.update()
    assert len(app.entries) == 1


@pytest.mark.desktop
def test_wavelength_ticks_are_plain_numbers(app, tmp_path):
    app.open_files([write_text_spectrum(tmp_path/"a.txt", start=6560, points=20)])
    ax = app.plot.ax
    for log, xlim in ((False, (6560, 6565)), (False, (900, 45000)), (True, (900, 45000)), (True, (6000, 7000))):
        app.log_x.set(log); app.set_scales(); app.plot.set_limits(list(xlim), [0, 2])
        app.plot.canvas.draw()
        labels = [t.get_text() for t in ax.get_xticklabels() + ax.get_xticklabels(minor=True) if t.get_text()]
        assert labels and all(text.replace(".", "").replace("−", "").isdigit() for text in labels), labels
        assert not ax.xaxis.get_offset_text().get_text()


@pytest.mark.desktop
def test_custom_lines_are_edited_drawn_and_saved(app, tmp_path):
    app.open_files([write_text_spectrum(tmp_path/"a.txt")])
    window = app.edit_custom_lines()
    assert app.edit_custom_lines() is window  # one editor at a time
    window.top.attributes("-alpha", 0.0)
    window.clear()
    window.text.insert("1.0", "5100 [Test]\nbad row\n")
    app.root.update()
    assert "1 custom line(s)" in window.status.cget("text") and "Ignored rows: 2" in window.status.cget("text")
    assert app.groups["custom"].get()  # entering lines turns them on
    app.plot.set_limits([5000, 5200], [0, 2]); app.draw_markers(); app.root.update()
    labels = {m.get_text() for m in app.plot.markers if hasattr(m, "get_text")}
    assert "[Test]" in labels

    def custom_position():
        return next(m.get_xdata()[0] for m in app.plot.markers
                    if getattr(m, "get_xdata", None) and 5099 < m.get_xdata()[0] < 5102)

    assert custom_position() == pytest.approx(5100)
    # Air input is drawn at its vacuum position on a vacuum axis.
    app.medium.set("vacuum"); app.redraw_all()
    assert custom_position() == pytest.approx(5101.42, abs=0.01)
    window.medium.set("vacuum"); window._changed()
    assert app.custom_medium == "vacuum"
    session = tmp_path/"s.json"
    app.save_session(session)
    app.custom_lines = ""
    app.open_session(session); app.root.update()
    assert app.custom_lines.startswith("5100 [Test]") and app.custom_medium == "vacuum"
    assert app.groups["custom"].get() and not window.exists()
    app.groups["custom"].set(False); app.draw_markers()
    assert "[Test]" not in {m.get_text() for m in app.plot.markers if hasattr(m, "get_text")}


@pytest.mark.desktop
def test_custom_line_lists_are_saved_and_loaded(app, tmp_path):
    from cmfgen_viewer.desktop.custom_lines import line_list_file, read_line_list

    assert line_list_file("# wavelengths: vacuum\n5000 A\n", "air") == "# wavelengths: air\n5000 A\n"
    assert read_line_list("# Medium = Vacuum\n# note\n6000 B\n") == ("# note\n6000 B\n", "vacuum")
    assert read_line_list("6000 B") == ("6000 B\n", None)
    window = app.edit_custom_lines()
    window.top.attributes("-alpha", 0.0)
    window.clear()
    window.text.insert("1.0", "5100 [Test]\n6000\n")
    window.medium.set("vacuum")
    saved = tmp_path/"lines.txt"
    window.save(saved)
    assert saved.read_text() == "# wavelengths: vacuum\n5100 [Test]\n6000\n"
    window.clear(); window.medium.set("air"); app.root.update()
    assert app.custom_lines == ""
    window.load(saved); app.root.update()
    assert window.get() == "5100 [Test]\n6000\n" and window.medium.get() == "vacuum"
    assert app.custom_lines == window.get() and app.custom_medium == "vacuum" and app.groups["custom"].get()
    # A plain list without the comment keeps the chosen convention; undo brings the previous list back.
    plain = tmp_path/"plain.txt"
    plain.write_text("4861.3 Hb\n")
    window.load(plain); app.root.update()
    assert window.get() == "4861.3 Hb\n" and window.medium.get() == "vacuum"
    window.text.edit_undo(); app.root.update()
    assert window.get().startswith("5100 [Test]")


@pytest.mark.desktop
def test_menus_share_the_panel_settings_and_follow_the_selection(app, tmp_path, monkeypatch):
    from cmfgen_viewer.desktop import menus

    bar = app.root.nametowidget(app.root["menu"])
    titles = [bar.entrycget(i, "label") for i in range(bar.index("end") + 1) if bar.type(i) == "cascade"]
    assert [t for t in titles if t] == ["File", "Spectrum", "View", "Lines", "Help"]
    view = bar.nametowidget(bar.entrycget(titles.index("View"), "menu"))
    labels = [view.entrycget(i, "label") for i in range(view.index("end") + 1) if view.type(i) != "separator"]
    assert "Log flux" in labels and "Reset view" in labels
    accelerator, _ = menus.shortcut("r")
    assert view.entrycget(labels.index("Reset view") + 2, "accelerator") == accelerator  # two separators before
    # Menu checkbuttons and the panel share variables.
    view.invoke(labels.index("Log flux") + 1)
    assert app.log_y.get() and app.plot.ax.get_yscale() == "log"
    # Spectrum entries are disabled until a spectrum is selected.
    spectrum = app.spectrum_menu
    assert spectrum.entrycget(0, "state") == "disabled"
    app.open_files([write_text_spectrum(tmp_path/"a.txt")])
    assert spectrum.entrycget(0, "state") == "normal"
    row, entry = app.selected()
    spectrum.invoke(0)
    assert entry.visible is False and app.tree.set(row, "shown") == ""
    # Shortcuts are bound application-wide.
    _, event = menus.shortcut("l")
    assert app.root.bind_all(event)
    shown = []
    monkeypatch.setattr(menus.messagebox, "showinfo", lambda *a, **k: shown.append((a, k)))
    menus.show_about(app.root)
    menus.show_mouse_and_keys(app.root)
    assert "matplotlib" in shown[0][1]["detail"] and "Double click" in shown[1][1]["detail"]
    assert menus.GUIDE.is_file()


def test_macos_app_name_is_set_only_on_macos(monkeypatch):
    from cmfgen_viewer.desktop import macos

    monkeypatch.setattr(macos.sys, "platform", "linux")
    assert macos.set_app_name("X") is False


@pytest.mark.desktop
def test_zoom_to_lines_and_ranges(app, tmp_path):
    app.open_files([write_text_spectrum(tmp_path/"a.txt")])  # 5000-5199.5 Å, read as air
    app.custom_lines = "5100 [Test]\n"
    menu = app.zoom_menu(app.root)
    app.fill_zoom_menu(menu)
    entries = {menu.entrycget(i, "label"): i for i in range(menu.index("end") + 1) if menu.type(i) != "separator"}
    assert list(entries) == ["Whole spectrum", "Optical (3800–7500 Å)", "Hydrogen", "Helium", "Metals", "Custom"]
    hydrogen = menu.nametowidget(menu.entrycget(entries["Hydrogen"], "menu"))
    states = {hydrogen.entrycget(i, "label").split(" · ")[0]: hydrogen.entrycget(i, "state")
              for i in range(hydrogen.index("end") + 1)}
    assert states["Hβ"] == "disabled"  # outside the shown spectrum
    custom = menu.nametowidget(menu.entrycget(entries["Custom"], "menu"))
    assert custom.entrycget(0, "label") == "[Test] · 5100.0 Å" and custom.entrycget(0, "state") == "normal"
    before = app.plot.limits()
    custom.invoke(0)
    xlim, ylim = app.plot.limits()
    assert xlim == pytest.approx([4950, 5250])
    app.plot.toolbar.back()
    assert app.plot.limits()[0] == pytest.approx(before[0])  # Back returns to the previous view
    # Positions follow the shown convention; rebuilding replaces the old submenus.
    app.medium.set("vacuum"); app.redraw_all()
    app.fill_zoom_menu(menu)
    custom = menu.nametowidget(menu.entrycget(menu.index("end"), "menu"))
    assert custom.entrycget(0, "label") == "[Test] · 5101.4 Å"
    assert len([w for w in menu.winfo_children()]) == 4
    menu.invoke(entries["Whole spectrum"])
    assert app.plot.limits()[0] == pytest.approx(app.plot.coverage())
    app.zoom_width.set("-5")
    assert app.zoom_to_line(5100) is False
    app.zoom_width.set("40")
    assert app.zoom_to_line(5100) and app.plot.limits()[0] == pytest.approx([5080, 5120])
    app.zoom_to_line(5170)  # continuum only: the flux axis fits that window
    low, high = app.plot.limits()[1]
    assert low > 0.85 and high < 1.15  # flat there; the whole spectrum spans 0.5-1
    session = tmp_path/"s.json"
    app.save_session(session)
    app.zoom_width.set("300")
    app.open_session(session)
    assert app.zoom_width.get() == "40"
    bar = app.root.nametowidget(app.root["menu"])
    view = bar.nametowidget(bar.entrycget(bar.index("View"), "menu"))
    assert view.type(view.index("end")) == "cascade" and view.entrycget(view.index("end"), "label") == "Zoom to"


@pytest.mark.desktop
def test_reddening_control_is_symmetric(app, tmp_path):
    app.open_files([write_text_spectrum(tmp_path/"a.txt")])
    param = app.params["ebv"]
    scale = next(w for w in param.spin.master.grid_slaves() if w.winfo_class() == "TScale"
                 and float(w.cget("from")) == -5.0)
    assert float(scale.cget("to")) == 5.0 and param.limits == (-10, 10)
    _, entry = app.selected()
    for typed, stored in (("-3.5", -3.5), ("-12", -10.0), ("7", 7.0)):
        param.spin.set(typed); param._from_spin()
        assert entry.transform.ebv == stored


@pytest.mark.desktop
def test_continuum_window_creates_and_updates_a_normalized_spectrum(app, tmp_path):
    x = np.linspace(4000, 7000, 6000)
    continuum = 1e-13*(1 + 0.3*np.sin(x/800))
    flux = continuum*(1 - 0.6*np.exp(-0.5*((x - 4861)/5)**2))
    path = tmp_path/"star.txt"
    path.write_text("\n".join(f"{w} {f}" for w, f in zip(x, flux)) + "\n")
    app.open_files([path])
    source_row, source = app.selected()
    app.params["redshift"]._from_scale(30.0)
    window = app.open_normalize()
    app.root.update()
    assert window.apply_button.cget("text") == "Create normalized spectrum"
    assert "Fitted" in window.status.cget("text")
    # Dragging on its plot adds windows (by default) or exclusions as rows.
    assert window.plot.span is not None and window.plot.toolbar.mode.name == "NONE"
    window.add_interval("exclusions", 4800, 4920)
    assert window.texts["exclusions"].get("1.0", "end-1c") == "4800.00, 4920.00"
    window.drag.set("zoom"); window._drag_changed()
    assert window.plot.span is None and window.plot.toolbar.mode.name == "ZOOM"
    window.numbers["order"].set("x"); window.method.set("polynomial")
    assert window.fit() is None and window.apply_button.instate(["disabled"])
    window.numbers["order"].set("4")
    window.normalized.set(True); window.fit(); window.show_result()
    assert set(window.plot.artists) == {"normalized", "unity"}
    window.apply(); app.root.update()
    row, normalized = app.selected()
    assert row != source_row and not source.visible and normalized.visible
    assert normalized.data.flux_mode == "normalized" and normalized.raw is source.data
    assert normalized.transform.redshift == pytest.approx(source.transform.redshift)
    assert np.allclose(normalized.data.flux[(x > 5000) & (x < 6900)], 1, atol=0.01)
    assert app.plot.ax.get_ylabel() == "Normalized flux"
    # The window now edits the new spectrum: Apply updates it in place.
    assert window.entry is normalized and window.apply_button.cget("text") == "Update"
    window.numbers["order"].set("6"); window.apply(); app.root.update()
    assert len(app.entries) == 2 and normalized.continuum["order"] == 6
    session = tmp_path/"s.json"
    app.save_session(session); app.open_session(session); app.root.update()
    reopened = list(app.entries.values())[1]
    assert reopened.continuum == normalized.continuum and reopened.name == "star.txt (normalized)"
    app.tree.selection_set(list(app.entries)[1]); app.root.update()
    window = app.open_normalize()
    assert window.apply_button.cget("text") == "Update"
    assert window.texts["exclusions"].get("1.0", "end-1c") == "4800.00, 4920.00"
    window.close()


@pytest.mark.desktop
def test_line_measurements_from_plot_drags_are_listed_and_saved(app, tmp_path):
    path = write_text_spectrum(tmp_path/"a.txt", points=2000)  # an absorption line at 5499.75 Å
    app.open_files([path])
    row, entry = app.selected()
    app.params["redshift"]._from_scale(100.0)
    window = app.open_measure()
    app.root.update()
    # The main plot's dragging now measures, and returns to zooming on close.
    assert app.plot.span is not None and app.plot.toolbar.mode.name == "NONE"
    # A drag in plotted wavelengths is measured in the file's own wavelengths.
    low, high = app.to_display(entry, [5480.0, 5520.0])
    assert app.from_display(entry, [low, high]) == pytest.approx([5480.0, 5520.0])
    result = window.measure_display(low, high)
    assert result["low"] == pytest.approx(5480.0) and result["high"] == pytest.approx(5520.0)
    assert result["ew"] == pytest.approx(0.5*2*np.sqrt(2*np.pi), rel=0.01)
    assert result["continuum"] == "unity"  # a text file of relative flux reads as normalized
    assert entry.measurements == [result] and len(window.tree.get_children()) == 1
    assert "EW" in window.details.cget("text")
    # The chosen measurement is drawn as a band where the spectrum is shown.
    bands = [m for m in app.plot.marker_spec[1] if m.get("color") == "#9467bd"]
    assert bands and bands[0]["min"] == pytest.approx(low)
    assert "ew_A" in window.copy() and app.root.clipboard_get().startswith("spectrum")
    # The Gaussian fit is drawn with its continuum where the spectrum is shown,
    # following its transform, and only while Gaussians are shown.
    assert len(app.plot.curves) == 2
    curve_x = app.plot.curves[1].get_xdata()
    assert curve_x[0] == pytest.approx(low) and curve_x[-1] == pytest.approx(high)
    app.params["log_scale"]._from_scale(1.0)
    assert np.nanmax(app.plot.curves[1].get_ydata()) == pytest.approx(10, rel=0.01)
    window.gaussian.set(False); app.draw_overlays()
    assert app.plot.curves == []
    window.gaussian.set(True); app.toggle_visible(row)
    assert app.plot.curves == []
    app.toggle_visible(row)
    assert len(app.plot.curves) == 2
    window.save(tmp_path/"m.csv")
    assert (tmp_path/"m.csv").read_text().count("\n") == 2
    assert window.measure_display(5000.0, 5000.1) is None and "five samples" in window.status.cget("text")
    session = tmp_path/"s.json"
    app.save_session(session); app.open_session(session); app.root.update()
    restored = list(app.entries.values())[0]
    assert restored.measurements[0]["ew"] == pytest.approx(result["ew"])
    assert len(window.tree.get_children()) == 1  # the open window follows the session
    window.tree.selection_set(window.tree.get_children()[0]); window.remove_selected()
    assert restored.measurements == [] and not window.tree.get_children()
    window.close()
    assert app.plot.span is None and app.plot.toolbar.mode.name == "ZOOM" and app.plot.curves == []
