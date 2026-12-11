"""Loading stored uploads as plot overlays and fit inputs."""

from io import BytesIO

from cmfgen_viewer.spectra.observed_spectrum import list_upload_manifests
from cmfgen_viewer.spectra.upload_loading import (
    OVERLAY_MEDIUM_CONFLICT,
    load_observed_overlays,
    load_upload,
    upload_root_path,
    upload_source_path,
)
from cmfgen_viewer.spectra.upload_service import create_upload_bundle

NORMALIZED = "\n".join(f"{4000 + 10 * i} {1 - 0.01 * (i % 3)}" for i in range(40)) + "\n"


def upload(root, name, *, medium="air"):
    return create_upload_bundle(root, filename=name, stream=BytesIO(NORMALIZED.encode()),
                                flux_mode="normalized", wavelength_medium=medium)


def overlays(root, tokens, view_mode="normalized"):
    return load_observed_overlays(root, list_upload_manifests(root), tokens,
                                  lambda_min=800.0, lambda_max=250000.0, view_mode=view_mode)


def test_upload_is_parsed_with_its_recorded_settings_and_named_after_its_file(tmp_path):
    entry = upload(tmp_path, "star.dat", medium="vacuum")
    source = upload_source_path(tmp_path, entry["token"], entry)
    parsed = load_upload(entry, source, lambda_min=800.0, lambda_max=250000.0)
    assert parsed["name"] == "star.dat"
    assert parsed["flux_mode"] == "normalized"
    assert parsed["wavelength_medium"] == "vacuum"


def test_missing_stored_file_has_no_source_path(tmp_path):
    entry = upload(tmp_path, "star.dat")
    assert upload_source_path(tmp_path, entry["token"], {**entry, "stored_name": ""}) is None
    upload_source_path(tmp_path, entry["token"], entry).unlink()
    assert upload_source_path(tmp_path, entry["token"], entry) is None


def test_upload_root_is_resolved_from_configuration(tmp_path):
    assert upload_root_path({"upload_root": str(tmp_path / "x" / "..")}) == tmp_path.resolve()


def test_overlays_keep_order_and_tokens(tmp_path):
    first, second = upload(tmp_path, "a.dat"), upload(tmp_path, "b.dat")
    parsed, entries, warnings = overlays(tmp_path, [second["token"], first["token"]])
    assert [item["name"] for item in parsed] == ["b.dat", "a.dat"]
    assert [item["token"] for item in parsed] == [second["token"], first["token"]]
    assert [entry["token"] for entry in entries] == [second["token"], first["token"]]
    assert warnings == []


def test_overlays_report_unavailable_missing_and_unreadable_uploads(tmp_path):
    good, missing, broken = upload(tmp_path, "good.dat"), upload(tmp_path, "gone.dat"), upload(tmp_path, "bad.dat")
    upload_source_path(tmp_path, missing["token"], missing).unlink()
    upload_source_path(tmp_path, broken["token"], broken).write_text("not a spectrum\n")
    parsed, entries, warnings = overlays(tmp_path, ["0" * 32, missing["token"], broken["token"], good["token"]])
    assert [item["name"] for item in parsed] == ["good.dat"]
    assert [entry["token"] for entry in entries] == [good["token"]]
    assert warnings[0] == f"Uploaded spectrum token '{'0' * 32}' is not available."
    assert warnings[1] == "Uploaded spectrum 'gone.dat' file is missing."
    assert warnings[2].startswith("Uploaded spectrum 'bad.dat' failed to load: ")
    assert len(warnings) == 3


def test_overlays_of_one_flux_mode_share_a_wavelength_convention(tmp_path):
    air, vacuum = upload(tmp_path, "air.dat"), upload(tmp_path, "vacuum.dat", medium="vacuum")
    parsed, _, warnings = overlays(tmp_path, [air["token"], vacuum["token"]])
    assert [item["name"] for item in parsed] == ["air.dat"]
    assert warnings == [OVERLAY_MEDIUM_CONFLICT]
    # Absolute views compare only absolute overlays, so normalized ones never conflict there.
    parsed, _, warnings = overlays(tmp_path, [air["token"], vacuum["token"]], view_mode="both")
    assert len(parsed) == 2 and warnings == []
