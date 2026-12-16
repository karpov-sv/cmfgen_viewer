"""Grid fitting of an opened spectrum and the desktop Fit tab, on a tiny BOSZ grid."""
import gzip
import time
from pathlib import Path

import numpy as np
import pytest

from cmfgen_viewer.core.job_store import JobStore
from cmfgen_viewer.desktop.session import PALETTE, ViewSettings, open_entry, read_session, save_session
from cmfgen_viewer.spectra.display import DisplaySpectrum, DisplayTransform
from cmfgen_viewer.spectra.spectrum_files import SpectrumFile
from cmfgen_viewer.spectra.wavelengths import air_to_vacuum
from cmfgen_viewer.spectra.spectrum_grid_fit import (available_grids, create_fit_job, default_fit_bounds,
                                                     fitted_transform, grid_models, grid_params_label,
                                                     load_grid_model, model_columns, model_reference, model_values,
                                                     observed_for_fit, reduced_chi2, run_fit_job, session_result)
from scripts.import_bosz_spectra import import_grid
from test_desktop_viewer import write_text_spectrum

C = 299792.458


@pytest.fixture
def grid(tmp_path):
    """Two BOSZ models with lines of different depth; returns the config naming the grid."""
    source = tmp_path/"download"
    source.mkdir()
    wave = np.linspace(4000, 7000, 3001)
    continuum = 1e8*(5000/wave)**3
    np.savetxt(source/"bosz2024_wave_r2000.txt", wave)
    for family, depth in (("ap", 0.5), ("mp", 0.1)):
        lines = sum(np.exp(-0.5*((wave - center)/3)**2) for center in (4500, 5000, 5800, 6500))
        name = f"bosz2024_{family}_t8000_g+4.0_m+0.00_a+0.00_c+0.00_v2_r2000_resam.txt.gz"
        with gzip.open(source/name, "wt") as handle:
            np.savetxt(handle, np.column_stack((continuum*(1 - depth*lines), continuum)))
    import_grid(source, tmp_path/"bosz", log=lambda _: None)
    return {"bosz_root": str(tmp_path/"bosz"), "tlusty_root": str(tmp_path/"none"),
            "phoenix_root": str(tmp_path/"none"), "powr_root": str(tmp_path/"none"),
            "summary_cache_db": str(tmp_path/"no_summary_cache.sqlite")}


def model_result(config, mode, family="ap"):
    """A result-like reference to one grid model."""
    root = Path(config["bosz_root"])
    relpath = next(p for p in root.rglob("*.npz") if f"_{family}_" in p.name).relative_to(root)
    return {"fit_source": "bosz", "model_name": relpath.stem, "model_path": f"bosz/{relpath.stem}",
            "spectrum_relpath": str(relpath), "continuum_relpath": ""}


def observed_from_model(config, mode, transform, medium="air"):
    """The "ap" model through a known display transform, as an observed spectrum."""
    model = load_grid_model(model_reference(model_result(config, mode), mode), config)
    x, y = DisplaySpectrum(model.wavelength, model.flux).evaluate(transform, medium=medium)
    keep = (x > 4300) & (x < 6700)
    flux_mode = "absolute" if mode == "both" else "normalized"
    return SpectrumFile(Path("/obs.txt"), "obs.txt", "observed", x[keep], y[keep], medium, flux_mode)


def run_search(config, spectrum, mode, **kwargs):
    store = JobStore(max_jobs=4)
    options = {"source": "bosz", "bounds": default_fit_bounds(mode, "bosz"), "wavelength_range": None, **kwargs}
    job_id = create_fit_job(store, spectrum, **options)
    run_fit_job(store, job_id, spectrum, **options, pool_size=1, config=config)
    return store.snapshot(job_id)


@pytest.mark.parametrize("mode", ["both", "normalized"])
def test_fit_recovers_the_transform_the_display_reproduces(grid, mode):
    absolute = mode == "both"
    truth = DisplayTransform(redshift=120/C, broadening_km_s=40, ebv=0.3 if absolute else 0.0,
                             log_scale=-20 if absolute else 0.0)
    observed = observed_from_model(grid, mode, truth)
    snapshot = run_search(grid, observed, mode)
    assert snapshot["status"] == "completed" and snapshot["total"] == 2
    best = snapshot["result"]["best_model"]
    assert "_ap_" in best["model_name"]
    fitted = fitted_transform(best, mode)
    assert fitted.redshift*C == pytest.approx(120, abs=1)
    assert fitted.broadening_km_s == pytest.approx(40, rel=0.02)
    assert fitted.ebv == pytest.approx(truth.ebv, abs=0.01)
    assert fitted.log_scale == pytest.approx(truth.log_scale, abs=0.01)
    # The fitted model, displayed with the fitted transform, lies on the observation.
    model = load_grid_model(model_reference(best, mode), grid)
    x, y = DisplaySpectrum(model.wavelength, model.flux).evaluate(fitted, medium="air")
    assert np.allclose(np.interp(observed.wavelength, x, y), observed.flux, rtol=0.01)


def test_observed_payload_crops_and_keeps_uncertainties():
    x = np.linspace(5000, 5100, 11)
    err = np.full(11, 0.1)
    err[3] = np.nan
    spectrum = SpectrumFile(Path("/s.txt"), "s.txt", "observed", x, np.ones(11), "air", "normalized", flux_err=err)
    observed = observed_for_fit(spectrum, (5020, 5060))
    assert observed["wavelength"] == pytest.approx([5020, 5030, 5040, 5050, 5060])
    assert observed["flux_err"] == [0.1, None, 0.1, 0.1, 0.1]
    assert observed["wavelength_medium"] == "air" and observed["flux_mode"] == "normalized"
    with pytest.raises(ValueError, match="Too few"):
        observed_for_fit(spectrum, (6000, 7000))


def test_search_reports_missing_candidates(grid):
    observed = observed_from_model(grid, "normalized", DisplayTransform())
    snapshot = run_search(grid, observed, "normalized", pattern="nothing*")
    assert snapshot["status"] == "failed" and "No BOSZ models" in snapshot["error"]


def test_result_labels_and_inventory(grid):
    item = {"grid_params": {"teff_k": 8000, "log_g": 4.0}, "grid_metadata": {"metallicity_dex": -0.5},
            "chi2": 30.0, "dof": 10}
    assert grid_params_label(item) == "Teff 8000 K, log g 4, [M/H] -0.5"
    assert reduced_chi2(item) == 3.0 and reduced_chi2({"rmse": 1}) is None
    assert available_grids("normalized", grid) == [("bosz", "BOSZ", 2)]


def test_session_keeps_fit_results_and_fitted_models(grid, tmp_path):
    observed_path = write_text_spectrum(tmp_path/"obs.txt")
    result = {**model_result(grid, "both"), "rmse": 0.1, "fit_params": {"redshift": 1e-4, "normalization": 2.0},
              "dof_eff_method": "autocorr"}
    fit = {"settings": {"source": "bosz", "mode": "normalized", "pattern": "", "bounds": {"redshift": [-0.01, 0.01]},
                        "wavelength_range": None},
           "status": "completed", "error": "", "results": [session_result(result)]}
    entries = [open_entry(observed_path, color=PALETTE[0], fit=fit),
               open_entry(None, color=PALETTE[1], grid_model=model_reference(result, "both"),
                          transform=fitted_transform(result, "both"), grid_config=grid)]
    assert "dof_eff_method" not in fit["results"][0]  # search diagnostics are not kept
    assert entries[1].data.kind == "model" and entries[1].name == result["model_path"]
    assert entries[1].transform.log_scale == pytest.approx(np.log10(2.0))
    session = tmp_path/"fit.json"
    save_session(session, entries, ViewSettings())
    rows, _ = read_session(session)
    assert rows[0]["fit"] == fit and rows[0]["grid_model"] is None
    reopened = open_entry(rows[1]["path"], color=PALETTE[1], grid_model=rows[1]["grid_model"],
                          transform=rows[1]["transform"], grid_config=grid)
    assert np.array_equal(reopened.data.flux, entries[1].data.flux)


@pytest.fixture
def fit_app(grid):
    pytest.importorskip("matplotlib")
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"No display for Tk: {exc}")
    root.attributes("-alpha", 0.0)  # see the app fixture in test_desktop_viewer
    from cmfgen_viewer.desktop.app import SpectrumApp
    application = SpectrumApp(root, fit_pool_size=1, grid_config=grid)
    yield application
    root.destroy()


@pytest.mark.desktop
def test_fit_tab_runs_a_search_and_adds_the_model(fit_app, grid, tmp_path):
    app, panel = fit_app, fit_app.fit_panel
    observed = observed_from_model(grid, "normalized", DisplayTransform(redshift=80/C, broadening_km_s=30),
                                   medium="vacuum")
    path = tmp_path/"obs.txt"
    path.write_text("\n".join(f"{w} {f}" for w, f in zip(observed.wavelength, observed.flux)) + "\n")
    app.open_files([path])
    app.root.update()
    row, entry = app.selected()
    app.native.set("vacuum"); app.set_native_medium()
    row, entry = app.selected()
    # The hidden tab only records the spectrum; it lists the grids once shown.
    assert panel.entry is entry and panel.stale and not panel.grid_box["values"]
    app.tabs.select(panel); app.root.update()
    assert not panel.stale and panel.grid_box.get().startswith("BOSZ")
    assert not panel.bounds["ebv"][1].winfo_ismapped()  # normalized fits do not redden
    # Velocity bounds are shown in km/s.
    assert float(panel.bounds["redshift"][1].get()) == pytest.approx(-0.02*C)
    # The plot shows air wavelengths; the range is taken in the file's vacuum ones.
    app.plot.set_limits([5000, 6000], [0, 2])
    panel._use_view()
    assert float(panel.lam_min.get()) == pytest.approx(air_to_vacuum(5000.0), abs=0.01)
    assert float(panel.lam_max.get()) == pytest.approx(air_to_vacuum(6000.0), abs=0.01)
    panel.lam_min.delete(0, "end")
    panel.lam_max.delete(0, "end")
    panel.start()
    deadline = time.monotonic() + 60
    while panel.job is not None and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.02)
    assert entry.fit["status"] == "completed", entry.fit
    assert len(panel.tree.get_children()) == 2 and "_ap_" in panel.selected_result()["model_name"]
    # The shown spectrum's own display shift carries over to the added model.
    entry.transform.redshift = 50/C
    model_row = app.add_fitted_model(entry, panel.selected_result())
    model = app.entries[model_row]
    assert model.grid_model and app.selected()[0] == row
    assert model.transform.redshift*C == pytest.approx(80 + 50, abs=1.5)
    # Selecting the model shows no fit controls; selecting the spectrum brings its results back.
    app.tree.selection_set(model_row); app.root.update()
    assert panel.fit_button.instate(["disabled"]) and not panel.tree.get_children()
    app.tree.selection_set(row); app.root.update()
    assert len(panel.tree.get_children()) == 2
    session = tmp_path/"s.json"
    app.save_session(session)
    app.close_all()
    app.open_session(session); app.root.update()
    entries = list(app.entries.values())
    assert entries[0].fit["status"] == "completed" and entries[1].grid_model == model.grid_model
    assert len(panel.tree.get_children()) == 2


def test_grid_model_columns_show_what_varies(grid):
    models, error = grid_models("bosz", "normalized", grid)
    assert error is None and len(models) == 2
    assert model_values(models[0])["teff_k"] == 8000
    # Only the atmosphere family differs between the two models.
    assert model_columns(models) == [("atmosphere_family", "family")]
    assert model_columns([{"grid_params": {"teff_k": 1, "z_over_zsun": 1}, "grid_metadata": {"metallicity_dex": 0}},
                          {"grid_params": {"teff_k": 2, "z_over_zsun": 2}, "grid_metadata": {"metallicity_dex": 0.3}}]
                         ) == [("teff_k", "Teff"), ("metallicity_dex", "[M/H]")]


@pytest.mark.desktop
def test_grid_browser_filters_sorts_and_opens_models(fit_app, grid, tmp_path):
    from cmfgen_viewer.desktop.grid_browser import name_matches

    assert name_matches("bosz2024_ap_t8000_g+4.0", "T8000*G+4") and not name_matches("bosz2024_ap", "mp")
    app = fit_app
    app.open_files([write_text_spectrum(tmp_path/"obs.txt")])
    app.selected()[1].transform.redshift = 100/C
    browser = app.open_grid_browser()
    assert app.open_grid_browser() is browser
    browser.top.attributes("-alpha", 0.0)
    app.root.update()
    assert browser.grid_box.get() == "BOSZ" and browser.status.cget("text") == "2 of 2 models"
    assert browser.tree["columns"] == ("atmosphere_family",)
    browser.sort_by("atmosphere_family"); browser.sort_by("atmosphere_family")
    assert [browser.tree.set(row, "atmosphere_family") for row in browser.tree.get_children()] == ["mp", "ap"]
    browser.pattern.set("_ap_")
    assert browser.status.cget("text") == "1 of 2 models"
    browser.tree.selection_set(browser.tree.get_children())
    rows = app.tree.get_children()
    browser.open_selected()
    added = [row for row in app.tree.get_children() if row not in rows]
    model = app.entries[added[0]]
    assert model.grid_model["mode"] == "both" and "_ap_" in model.name
    assert model.transform.redshift == pytest.approx(100/C)  # placed at the selected spectrum's velocity
    session = tmp_path/"s.json"
    app.save_session(session)
    app.open_session(session)
    assert [e.grid_model for e in app.entries.values()][1] == model.grid_model


@pytest.fixture
def cmfgen_grid(tmp_path):
    """Two summarized CMFGEN models (deep and shallow lines) in a summary cache; returns (config, key)."""
    from cmfgen_viewer.model.summary import ModelSummary
    from cmfgen_viewer.spectra.spectrum_grid_fit import cmfgen_grid_key
    from cmfgen_viewer.spectra.summary_cache import upsert_model_summary
    from test_spectrum_display import write_obs

    root = tmp_path/"models"
    wave = np.geomspace(3800, 7200, 6000)
    frequencies = 2.99792458e18/wave/1e15  # CMFGEN writes 10^15 Hz, descending
    continuum = 1e3*frequencies**2  # falls with wavelength, as the reader's floor trimming expects
    lines = sum(np.exp(-0.5*((wave - center)/2.5)**2) for center in (4861.3, 5875.6, 6562.8))
    database = tmp_path/"summaries.sqlite"
    for name, depth, teff in (("deep", 0.6, 30000.0), ("shallow", 0.15, 35000.0)):
        write_obs(root/"grid"/name/"obs"/"obs_fin", frequencies, continuum*(1 - depth*lines))
        write_obs(root/"grid"/name/"obs"/"obs_cont", frequencies, continuum)
        upsert_model_summary(str(database), basepath=str(root), relpath=f"grid/{name}", model_dir=root/"grid"/name,
                             model_name=name, summary=ModelSummary(name=name, effective_temperature=teff, log_g=3.5,
                                                                   luminosity=1e5, mass_loss_rate=1e-7),
                             vadat_mtime=0.0, mod_sum_mtime=0.0)
    # A summarized model without spectra is not offered.
    upsert_model_summary(str(database), basepath=str(root), relpath="grid", model_dir=root/"grid", model_name="x",
                         summary=ModelSummary(name="x"), vadat_mtime=0.0, mod_sum_mtime=0.0)
    config = {"summary_cache_db": str(database), **{f"{s}_root": str(tmp_path/"none")
                                                    for s in ("tlusty", "bosz", "phoenix", "powr")}}
    return config, cmfgen_grid_key(str(root))


def test_cmfgen_grids_come_from_the_summary_cache(cmfgen_grid):
    from cmfgen_viewer.spectra.spectrum_grid_fit import grid_label

    config, key = cmfgen_grid
    root = Path(key.removeprefix("cmfgen:"))
    assert grid_label(key) == f"CMFGEN {root.parent.name}/models"  # the last two folders of the root
    assert available_grids("both", config) == [(key, grid_label(key), 2)]
    models, error = grid_models(key, "normalized", config)
    assert error is None and [m["model_name"] for m in models] == ["grid/deep", "grid/shallow"]
    assert model_columns(models) == [("teff_k", "Teff")]
    assert model_values(models[0])["log_mdot_msun_yr"] == -7.0
    absolute = load_grid_model(model_reference(models[0], "both"), config)
    normalized = load_grid_model(model_reference(models[0], "normalized"), config)
    assert absolute.flux_mode == "absolute" and absolute.name == "cmfgen/grid/deep"
    far = np.argmin(abs(normalized.wavelength - 5300))
    assert normalized.flux[far] == pytest.approx(1.0) and normalized.flux.min() == pytest.approx(0.4, abs=0.02)


def test_cmfgen_fit_recovers_velocity_reddening_and_distance(cmfgen_grid):
    config, key = cmfgen_grid
    models, _ = grid_models(key, "both", config)
    model = load_grid_model(model_reference(models[0], "both"), config)
    truth = DisplayTransform(redshift=100/C, broadening_km_s=60, ebv=0.2, log_scale=-2*np.log10(2.0))
    x, y = DisplaySpectrum(model.wavelength, model.flux).evaluate(truth, medium="air")
    keep = (x > 4300) & (x < 6900)
    observed = SpectrumFile(Path("/obs.txt"), "obs.txt", "observed", x[keep], y[keep], "air", "absolute")
    store = JobStore(max_jobs=2)
    bounds = default_fit_bounds("both", key)
    assert "distance_kpc" in bounds  # CMFGEN fits a distance, not a free factor
    job_id = create_fit_job(store, observed, source=key, bounds=bounds, wavelength_range=None)
    run_fit_job(store, job_id, observed, source=key, bounds=bounds, wavelength_range=None, pool_size=1,
                config=config)
    snapshot = store.snapshot(job_id)
    assert snapshot["status"] == "completed" and snapshot["total"] == 2
    best = session_result(snapshot["result"]["best_model"], key)
    assert best["model_name"] == "grid/deep" and best["model_dir"] == models[0]["model_dir"]
    assert best["fit_params"]["distance_kpc"] == pytest.approx(2.0, rel=0.01)
    fitted = fitted_transform(best, "both")
    assert fitted.redshift*C == pytest.approx(100, abs=2) and fitted.ebv == pytest.approx(0.2, abs=0.01)
    assert grid_params_label(best).startswith("Teff 30000 K, log g 3.5, L 1e+05 L☉")
    # The fitted model, displayed with the fitted transform, lies on the observation.
    shown = load_grid_model(model_reference(best, "both"), config)
    fx, fy = DisplaySpectrum(shown.wavelength, shown.flux).evaluate(fitted, medium="air")
    assert np.allclose(np.interp(observed.wavelength, fx, fy), observed.flux, rtol=0.01)


@pytest.mark.desktop
def test_grid_browser_opens_cmfgen_models(cmfgen_grid, tmp_path):
    pytest.importorskip("matplotlib")
    tk = pytest.importorskip("tkinter")
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        pytest.skip(f"No display for Tk: {exc}")
    root.attributes("-alpha", 0.0)
    from cmfgen_viewer.desktop.app import SpectrumApp

    config, key = cmfgen_grid
    try:
        app = SpectrumApp(root, grid_config=config)
        browser = app.open_grid_browser()
        browser.top.attributes("-alpha", 0.0)
        app.root.update()
        assert browser.grid_box.get().startswith("CMFGEN ") and browser.status.cget("text") == "2 of 2 models"
        assert browser.tree["columns"] == ("teff_k",)
        browser.mode.set("normalized"); browser.load()
        browser.tree.selection_set(browser.tree.get_children()[0])
        browser.open_selected()
        (entry,) = app.entries.values()
        assert entry.grid_model["source"] == "cmfgen" and entry.data.flux_mode == "normalized"
        session = tmp_path/"s.json"
        app.save_session(session)
        app.open_session(session)
        assert list(app.entries.values())[0].grid_model == entry.grid_model
    finally:
        root.destroy()


def test_fit_with_diagnostic_regions_scores_each_window(grid):
    from cmfgen_viewer.spectra.fit_regions import parse_fit_regions

    observed = observed_from_model(grid, "normalized", DisplayTransform(redshift=80/C, broadening_km_s=30))
    regions = parse_fit_regions("Line 5000, 4985, 5015\nLine 5800, 5785, 5815", "Mask, 4990, 4995")
    snapshot = run_search(grid, observed, "normalized", regions=regions)
    assert snapshot["status"] == "completed" and snapshot["fit_regions"] == regions
    best = snapshot["result"]["best_model"]
    assert "_ap_" in best["model_name"] and best["fit_params"]["redshift"]*C == pytest.approx(80, abs=2)
    scores = {score["label"]: score for score in best["window_scores"]}
    assert set(scores) == {"Line 5000", "Line 5800"}
    # The excluded pixels are not scored: the first window keeps fewer samples than the second.
    assert scores["Line 5000"]["points"] < scores["Line 5800"]["points"]
    assert "window_scores" in session_result(best)
    with pytest.raises(ValueError, match="30 usable"):
        observed_for_fit(observed, None, parse_fit_regions("4985, 4990", ""))


@pytest.mark.desktop
def test_fit_tab_regions_are_edited_drawn_zoomed_and_fitted(fit_app, grid, tmp_path):
    app, panel = fit_app, fit_app.fit_panel
    observed = observed_from_model(grid, "normalized", DisplayTransform(redshift=80/C, broadening_km_s=30),
                                   medium="vacuum")
    path = tmp_path/"obs.txt"
    path.write_text("\n".join(f"{w} {f}" for w, f in zip(observed.wavelength, observed.flux)) + "\n")
    app.open_files([path])
    app.native.set("vacuum"); app.set_native_medium()
    app.tabs.select(panel); app.root.update()
    row, entry = app.selected()
    assert panel.regions_summary.cget("text") == "none (whole range)"
    editor = panel.edit_regions()
    editor.top.attributes("-alpha", 0.0)
    assert panel.edit_regions() is editor
    editor.set_text("windows", "Line 5000, 4985, 5015\nLine 5800, 5785, 5815")
    app.plot.set_limits([4990, 4995], [0, 2])  # air on the plot; the file is vacuum
    editor.add_view("exclusions")
    low, high = air_to_vacuum(np.array([4990.0, 4995.0]))
    assert entry.regions == {"windows": "Line 5000, 4985, 5015\nLine 5800, 5785, 5815",
                             "exclusions": f"{low:.2f}, {high:.2f}"}
    assert panel.regions_summary.cget("text") == "2 windows, 1 exclusion"
    assert editor.status.cget("text") == "Selection: 2 windows, 1 exclusion."
    # Bands are drawn for the selected spectrum, where its wavelengths are shown (air here).
    app.plot.set_limits([4900, 5100], [0, 2]); app.plot.refresh()
    colors = [m.get_facecolor()[:3] for m in app.plot.markers if m.__class__.__name__ == "Rectangle"]
    assert len(colors) == 2
    app.show_regions.set(False); app.draw_markers()
    assert not [m for m in app.plot.markers if m.__class__.__name__ == "Rectangle"]
    app.show_regions.set(True); app.draw_markers()
    # Zoom to offers the windows, at their drawn positions.
    menu = app.zoom_menu(app.root)
    app.fill_zoom_menu(menu)
    windows = menu.nametowidget(menu.entrycget(3, "menu"))
    assert menu.entrycget(3, "label") == "Diagnostic windows"
    assert windows.entrycget(0, "label") == "Line 5000 · 4985–5015 Å"
    windows.invoke(0)
    assert app.plot.limits()[0] == pytest.approx(app.to_display(entry, [4985, 5015]))
    editor.add_tellurics()  # the O₂ γ band overlaps 4300-6700 Å; added in the file's vacuum wavelengths
    assert editor.get()["exclusions"].splitlines()[1].startswith("Telluric O₂ γ + O₄, 627")
    editor.add_tellurics()
    assert "No telluric band" in editor.status.cget("text") and len(editor.get()["exclusions"].splitlines()) == 2
    # A fit uses the regions and reports per-window scores.
    panel.start()
    deadline = time.monotonic() + 60
    while panel.job is not None and time.monotonic() < deadline:
        app.root.update()
        time.sleep(0.02)
    assert entry.fit["status"] == "completed" and entry.fit["settings"]["regions"] == entry.regions
    assert "Line 5000:" in panel.details.cget("text")
    # Invalid regions stop a fit before it starts.
    editor.set_text("windows", "4985, 5015\n5000, 5050")
    assert "overlap" in editor.status.cget("text")
    panel.start()
    assert panel.job is None and "overlap" in panel.status.cget("text")
    editor.set_text("windows", "Line 5000, 4985, 5015")
    session = tmp_path/"s.json"
    app.save_session(session)
    app.open_session(session)
    assert not editor.exists() and list(app.entries.values())[0].regions == entry.regions
