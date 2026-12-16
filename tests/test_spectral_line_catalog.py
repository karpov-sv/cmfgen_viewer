"""The shared line catalog: Python positions and the page embedding for spectral_lines.js."""
import json

from cmfgen_viewer.core.locations import SPECTRAL_LINES_FILE
from cmfgen_viewer.spectra.line_catalog import (line_catalog, line_groups, parse_custom_lines, reference_lines,
                                                telluric_bands)


def test_catalog_entries_are_valid_and_sorted_by_vacuum_wavelength():
    data = line_catalog()
    assert set(line_groups()) == {"hydrogen", "helium", "metals", "custom"}
    lines = reference_lines("vacuum")
    assert len(lines) == len(data["lines"]) > 50
    assert [row["vacuum"] for row in lines] == sorted(row["vacuum"] for row in lines)


def test_reference_positions_match_the_browser_conventions():
    # Same expectations as tests/custom_spectral_lines.cjs for referenceLines('air', 0.01).
    halpha = next(row for row in reference_lines("air", 0.01) if row["label"] == "Hα")
    assert 6628 < halpha["wavelength"] < 6629
    vacuum = next(row for row in reference_lines("vacuum") if row["label"] == "Hα")
    assert vacuum["wavelength"] == 6564.614
    # An air-rest entry converts to vacuum, and back to its stored value in air.
    he = next(row for row in reference_lines("air") if row["label"] == "He I" and row["vacuum"] > 5877)
    assert abs(he["wavelength"] - 5875.6148) < 1e-6
    # The UV stays vacuum in either convention.
    lya = next(row for row in reference_lines("air") if row["label"] == "Lyα")
    assert lya["wavelength"] == 1215.6682


def test_custom_lines_follow_the_browser_rules():
    # Same cases as parseCustomLines in tests/custom_spectral_lines.cjs.
    text = "# comment\n5000 Label with spaces\n6.0D3, Comma label\n7000\n-1 bad\nInfinity bad\n3foo\n0\n"
    lines, invalid = parse_custom_lines(text, "vacuum")
    assert [row[0] for row in lines] == ["Label with spaces", "Comma label", "7000 Å"]
    assert lines[1][2] == 6000 and invalid == [5, 6, 7, 8]
    assert parse_custom_lines("1e309\n1e-999\nNaN\n1e3junk", "air") == ([], [1, 2, 3, 4])
    custom, _ = parse_custom_lines("6562.8 Halpha\n1215.67 Lyalpha")  # air by default
    rows = {row["label"]: row for row in reference_lines("air", 0.0, custom) if row["group"] == "custom"}
    assert abs(rows["Halpha"]["wavelength"] - 6562.8) < 1e-8 and rows["Halpha"]["vacuum"] > 6564
    assert rows["Lyalpha"]["vacuum"] == 1215.67  # UV input stays vacuum


def test_telluric_bands_are_stored_in_air():
    air = telluric_bands("air")
    assert (air[1]["min"], air[1]["max"]) == (6860, 6970)
    vacuum = telluric_bands("vacuum")
    assert vacuum[1]["min"] > 6861 and vacuum[1]["max"] > air[1]["max"]


def test_pages_embed_the_catalog_before_the_line_script():
    from cmfgen_viewer import create_app
    from flask import render_template_string

    app = create_app()
    with app.test_request_context("/"):
        html = render_template_string("{% include '_spectral_line_data.html' %}")
    prefix = "<script>window.CmfgenSpectralLineData = "
    assert html.startswith(prefix) and html.rstrip().endswith(";</script>")
    embedded = json.loads(html.strip()[len(prefix):-len(";</script>")])
    assert embedded == json.loads(SPECTRAL_LINES_FILE.read_text(encoding="utf-8"))
