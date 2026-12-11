from io import BytesIO
import hashlib
import json

import numpy as np
import pytest

from cmfgen_viewer.web.app import create_app
from cmfgen_viewer.spectra.grid_catalog import discover_grid_fit_candidates, imported_grid_inventory
from cmfgen_viewer.spectra.grid_fitting import build_tlusty_model_series
from cmfgen_viewer.spectra.grid_storage import load_spectrum
from cmfgen_viewer.spectra.upload_service import create_upload_bundle
from cmfgen_viewer.spectra.wavelengths import air_to_vacuum, vacuum_to_air
from scripts.import_powr_spectra import import_grid
from scripts.download_powr_ob_spectra import validate_parameters


@pytest.fixture
def powr_case(tmp_path):
    source = tmp_path / "source"
    for product in ("line", "line_calib"):
        directory = source / f"griddl-wne-{product}"
        directory.mkdir(parents=True)
        (directory / "modelparameters.txt").write_text(
            "Parameter summary for Galactic Metallicity MW WNE grid\n"
            "   03-06 31623.00 31.6228 12.0 3.170 5.30 -4.98 1600 1.01 31506\n")
        # Exercise the published case where the two native axes differ.
        wave = np.linspace(3099.1, 9996.476, 600 if product == "line" else 700)
        norm = 1 + 2 * np.exp(-0.5 * ((wave - 4686) / 30) ** 2)
        values = norm if product == "line" else np.log10(norm * 1e-5 * (wave / 5000) ** -3)
        np.savetxt(directory / f"wne_03-06_{product}.txt", np.column_stack((wave, values)))
    root = tmp_path / "grid"
    assert import_grid(source, root, log=lambda _: None) == 1
    return source, root


def discover(root, mode="both"):
    return discover_grid_fit_candidates(
        {"powr_root": str(root)}, fit_source="powr", mode=mode,
        basepath="unused", summary_cache_db="unused", model_name_pattern="",
    )


def test_import_native_products_metadata_and_inventory(powr_case):
    source, root = powr_case
    stored = load_spectrum(root / "spectra/wne_03-06.npz")
    for mode, product in (("both", "line_calib"), ("normalized", "line")):
        raw = np.loadtxt(source / f"griddl-wne-{product}/wne_03-06_{product}.txt")
        wave, values, error = build_tlusty_model_series(
            mode=mode, spectrum_path=root / "spectra/wne_03-06.npz", continuum_path=None,
            as_arrays=True,
        )
        assert error is None
        np.testing.assert_array_equal(wave, air_to_vacuum(raw[:, 0]))
        expected = 10 ** raw[:, 1] / vacuum_to_air(wave, flux_jacobian=True) if mode == "both" else raw[:, 1]
        np.testing.assert_array_equal(values, expected)
        candidates, error = discover(root, mode)
        assert error is None and len(candidates) == 1
        candidate = candidates[0]
        assert candidate["grid_params"]["r_trans_rsun"] == 31.6228
        assert candidate["grid_metadata"]["t_23_k"] == 31506
        assert candidate["grid_metadata"]["atmosphere_family"] == "MW WNE"
    assert stored["normalized_wavelength_angstrom"].size == 600
    selected = load_spectrum(root / "spectra/wne_03-06.npz", keys=["normalized_flux_candidate"])
    np.testing.assert_array_equal(selected["normalized_flux_candidate"], stored["normalized_flux_candidate"])
    candidates, error = discover_grid_fit_candidates(
        {"powr_root": str(root)}, fit_source="powr", mode="both",
        basepath="unused", summary_cache_db="unused", model_name_pattern="",
        observed={"observation_type": "photometry", "wavelength": [22000], "band_width": [1000]},
    )
    assert not candidates and error
    manifest = json.loads((root / "manifest.json").read_text())
    assert all(len(item["sha256"]) == 64 for item in manifest["files"])
    inventory = next(row for row in imported_grid_inventory({"powr_root": str(root)}) if row["source"] == "powr")
    assert inventory["absolute_candidates"] == inventory["normalized_candidates"] == 1
    with pytest.raises(FileExistsError):
        import_grid(source, root)


@pytest.mark.parametrize("problem", ["missing", "parameters", "flux", "axis"])
def test_invalid_import_never_publishes(powr_case, tmp_path, problem):
    source, _ = powr_case
    path = source / "griddl-wne-line_calib/wne_03-06_line_calib.txt"
    if problem == "missing":
        path.unlink()
    elif problem == "parameters":
        table = path.parent / "modelparameters.txt"
        table.write_text(table.read_text().replace("31623.00", "32000.00"))
    else:
        values = np.loadtxt(path)
        values[10, 1 if problem == "flux" else 0] = np.nan if problem == "flux" else values[9, 0]
        np.savetxt(path, values)
    output = tmp_path / "failed"
    with pytest.raises(ValueError):
        import_grid(source, output, log=lambda _: None)
    assert not output.exists()
    assert not list(tmp_path.glob(".failed-import-*"))


@pytest.mark.parametrize("mode", ["both", "normalized"])
def test_fit_job_and_overlay(powr_case, tmp_path, monkeypatch, mode):
    _, root = powr_case
    wave, flux, error = build_tlusty_model_series(
        mode=mode, spectrum_path=root / "spectra/wne_03-06.npz", continuum_path=None, as_arrays=True,
    )
    assert error is None
    stream = BytesIO()
    np.savetxt(stream, np.column_stack((wave, flux * (0.01 if mode == "both" else 1))))
    stream.seek(0)
    upload_root = tmp_path / "uploads"
    manifest = create_upload_bundle(upload_root, filename="observed.dat", stream=stream,
                                    flux_mode="absolute" if mode == "both" else "normalized",
                                    wavelength_medium="vacuum")
    app = create_app(basepath=str(tmp_path), upload_root=str(upload_root), fit_pool_size_max=1)
    app.testing = True
    app.config["CMFGEN_VIEWER"]["powr_root"] = str(root)

    class InlineThread:
        def __init__(self, *, target, kwargs, daemon):
            self.target, self.kwargs = target, kwargs

        def start(self):
            self.target(**self.kwargs)

    monkeypatch.setattr("cmfgen_viewer.web.grid_views.Thread", InlineThread)
    client = app.test_client()
    token = manifest["token"]
    page = client.get(f"/uploads/view/{token}?fit_source=powr")
    assert page.status_code == 200 and b'data-fit-source="powr"' in page.data
    form = {"fit_source": "powr", "mode": mode}
    for param in ("redshift", "broadening_km_s", "ebv"):
        form[f"fit_{param}_min"] = form[f"fit_{param}_max"] = "0"
    response = client.post(f"/uploads/fit-grid/{token}", data=form)
    assert response.status_code == 200, response.get_json()
    job = response.get_json()["job_id"]
    status = client.get(f"/uploads/fit-grid/status/{job}").get_json()
    assert status["status"] == "completed" and status["successful"] == 1
    best = status["result"]["best_model"]
    assert best["grid_metadata"]["log_mdot_msun_yr"] == -4.98
    assert best["grid_params"]["r_trans_rsun"] == 31.6228
    overlay = client.get(f"/uploads/fit-grid/overlay/{job}?which=final")
    assert overlay.status_code == 200, overlay.get_json()
    trace = overlay.get_json()["trace"]
    assert trace["fit_source"] == "powr"
    np.testing.assert_allclose(trace["y"], np.interp(trace["x"], wave, flux) * (0.01 if mode == "both" else 1), rtol=1e-5)


def make_ob_download(source):
    """A downloader-format OB pair with the original parameter-file syntax."""
    model = "19-26"
    parameters = b'''* FUNDAMENTAL PARAMETERS
* TEFF = 19000 K
* LOG G_GRAV = 2.60 [CGS]
* LOG L = 5.29 L_SUN
* RSTAR = 40.865 R_SUN
* M-DOT = -7.000 DEX
* VFINAL = 585 KM/S
* VDOP = 30 KM/S
* VTURB = 7.07 KM/S
'''
    wave = np.linspace(3099.1, 9996.878, 600)
    files = {f"parameters/ob-i_{model}.txt": parameters}
    for product, suffix, flux in (("normalized", "line", np.ones(600)),
                                  ("calibrated", "line_calib", np.full(600, -5.0))):
        stream = BytesIO()
        np.savetxt(stream, np.column_stack((wave, flux)))
        files[f"{product}/ob-i_{model}_{suffix}.txt"] = stream.getvalue()
    for relative, payload in files.items():
        path = source / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    (source / "download_manifest.json").write_text(json.dumps({
        "grid": "ob-i", "available_models": [model],
        "models": {model: validate_parameters(parameters, model)},
        "files": {name: {"sha256": hashlib.sha256(payload).hexdigest()} for name, payload in files.items()},
    }))


def test_ob_import_append_preserves_wr_models_and_parameters(powr_case, tmp_path):
    _, root = powr_case
    wr_path = root / "spectra/wne_03-06.npz"
    original = wr_path.read_bytes()
    source = tmp_path / "download" / "ob-i"
    make_ob_download(source)
    assert import_grid(source.parent, root, append=True, log=lambda _: None) == 1
    assert wr_path.read_bytes() == original
    for mode in ("both", "normalized"):
        candidates, error = discover(root, mode)
        assert error is None and len(candidates) == 2
        ob = next(c for c in candidates if c["model_name"] == "ob-i_19-26")
        assert ob["grid_params"]["log_g"] == 2.6
        assert ob["grid_params"]["vturb_km_s"] is None
        assert ob["grid_metadata"]["derived_vturb_km_s"] == 7.07
        assert ob["grid_metadata"]["rstar_rsun"] == 40.865
        assert ob["grid_metadata"]["vdop_km_s"] == 30
        assert ob["grid_metadata"]["model_family"] == "ob"
    index = (root / "models.csv").read_bytes()
    manifest = json.loads((root / "manifest.json").read_text())
    assert manifest["total_models"] == len(manifest["models"]) == 2
    assert manifest["previous_imports"][0]["files"]
    with pytest.raises(ValueError, match="Duplicate"):
        import_grid(source, root, append=True, log=lambda _: None)
    assert (root / "models.csv").read_bytes() == index


@pytest.mark.parametrize("problem", ["checksum", "missing", "manifest"])
def test_bad_ob_import_keeps_existing_catalogue(powr_case, tmp_path, problem):
    _, root = powr_case
    source = tmp_path / "ob-i"
    make_ob_download(source)
    path = source / "normalized/ob-i_19-26_line.txt"
    if problem == "checksum":
        path.write_text("incorrect contents")
    elif problem == "missing":
        path.unlink()
    else:
        manifest_path = source / "download_manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["models"]["19-26"]["log_g"] = 3.0
        manifest_path.write_text(json.dumps(manifest))
    original = {name: (root / name).read_bytes() for name in ("manifest.json", "models.csv")}
    with pytest.raises((ValueError, FileNotFoundError)):
        import_grid(source, root, append=True, log=lambda _: None)
    assert all((root / name).read_bytes() == payload for name, payload in original.items())


def test_ob_partial_import_records_exclusions_and_still_rejects_bad_checksums(powr_case, tmp_path):
    _, root = powr_case
    source = tmp_path / "ob-i"
    make_ob_download(source)
    path = source / "download_manifest.json"
    manifest = json.loads(path.read_text())
    manifest["available_models"].append("37-42")
    manifest["failures_last_run"] = [{"model": "37-42", "error": "Wrong model parameters"}]
    path.write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="Incomplete"):
        import_grid(source, root, append=True, log=lambda _: None)
    original = (source / "normalized/ob-i_19-26_line.txt").read_bytes()
    (source / "normalized/ob-i_19-26_line.txt").write_bytes(original + b"\n")
    with pytest.raises(ValueError, match="altered"):
        import_grid(source, root, append=True, allow_incomplete_ob=True, log=lambda _: None)
    (source / "normalized/ob-i_19-26_line.txt").write_bytes(original)
    assert import_grid(source, root, append=True, allow_incomplete_ob=True, log=lambda _: None) == 1
    excluded = json.loads((root / "manifest.json").read_text())["excluded_ob_models"]
    assert len(excluded) == 1 and excluded[0]["model"] == "37-42"
    assert excluded[0]["download_errors"][0]["error"] == "Wrong model parameters"
