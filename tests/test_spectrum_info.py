"""Spectrum file summaries and FITS headers for the desktop info window."""
import numpy as np
import pytest

from cmfgen_viewer.spectra.spectrum_files import load_spectrum_file
from cmfgen_viewer.spectra.spectrum_info import fits_headers, header_card_parts, header_resolution, spectrum_summary
from test_desktop_viewer import app
from test_spectrum_display import write_obs


def write_fits(path, *, resolution=None):
    from astropy.io import fits

    wave = np.geomspace(4000, 7000, 2000)  # constant λ/Δλ
    primary = fits.PrimaryHDU()
    primary.header["OBJECT"] = "HD 000000"
    if resolution is not None:
        primary.header["SPEC_RES"] = resolution
    table = fits.BinTableHDU.from_columns([fits.Column("WAVE", "D", array=wave),
                                           fits.Column("FLUX", "D", array=np.ones_like(wave))], name="SPECTRUM")
    fits.HDUList([primary, table]).writeto(path)
    return path, wave


def test_fits_summary_reports_sampling_header_resolution_and_headers(tmp_path):
    path, wave = write_fits(tmp_path/"star.fits", resolution=22500)
    rows = dict(spectrum_summary(load_spectrum_file(path)))
    assert rows["Type"] == "Observed: FITS table"
    assert rows["Points"] == "2,000"
    assert rows["Wavelength range"] == "4,000 – 7,000 Å"
    step = np.log(7000/4000)/1999
    assert rows["Sampling λ/Δλ"].startswith(f"median {1/step:,.6g}"[:12])
    assert rows["Resolving power (header)"] == "22,500 (SPEC_RES)"
    headers = fits_headers(path)
    assert [label for label, _ in headers] == ["HDU 0", "HDU 1 SPECTRUM"]
    assert "OBJECT  = 'HD 000000'" in headers[0][1] and "TTYPE1  = 'WAVE" in headers[1][1]
    assert all(len(line) <= 80 for _, text in headers for line in text.splitlines())


@pytest.mark.parametrize("line, expected", [
    ("SIMPLE  =                    T / conforms to FITS standard",
     [("SIMPLE", "keyword"), ("=", "equals"), ("T", "value"), ("/ conforms to FITS standard", "comment")]),
    ("OBJECT  = 'HD 12 / x''s'       / slash and quote inside the string",
     [("OBJECT", "keyword"), ("=", "equals"), ("'HD 12 / x''s'", "string"),
      ("/ slash and quote inside the string", "comment")]),
    ("CRVAL1  =               4000.5", [("CRVAL1", "keyword"), ("=", "equals"), ("4000.5", "value")]),
    ("HIERARCH ESO DET CHIP NAME = 'CCD-44' / detector",
     [("HIERARCH ESO DET CHIP NAME", "keyword"), ("=", "equals"), ("'CCD-44'", "string"), ("/ detector", "comment")]),
    ("CONTINUE  'more text&'  / long string", [("CONTINUE", "keyword"), ("'more text&'", "string"),
                                               ("/ long string", "comment")]),
    ("HISTORY reduced with pipeline v1 = ok", [("HISTORY", "keyword"), ("reduced with pipeline v1 = ok", "commentary")]),
    ("        free text card", [("free text card", "plain")]),
])
def test_header_cards_split_into_coloured_parts(line, expected):
    parts = header_card_parts(line)
    assert "".join(text for text, _ in parts) == line
    assert [(text.strip(), kind) for text, kind in parts if text.strip()] == expected


def test_missing_header_resolution_is_stated(tmp_path):
    path, _ = write_fits(tmp_path/"plain.fits")
    assert header_resolution(path) is None
    assert dict(spectrum_summary(load_spectrum_file(path)))["Resolving power (header)"] == "not stated"


def test_text_and_cmfgen_summaries(tmp_path):
    text = tmp_path/"star.txt"
    text.write_text("5000 1\n5001 2\n5003 nan\n5004 3\n")
    rows = spectrum_summary(load_spectrum_file(text))
    labels = dict(rows)
    assert labels["Type"] == "Observed: Text table" and labels["Wavelengths in file"] == "air"
    assert "Resolving power (header)" not in labels
    obs = tmp_path/"model"/"obs"/"obs_fin"
    write_obs(obs, [1.0, 0.75, 0.5], [4.0, 3.0, 2.0])
    labels = dict(spectrum_summary(load_spectrum_file(obs)))
    assert labels["Type"] == "Model: CMFGEN observer-frame spectrum"
    assert labels["Flux"].startswith("F_λ") and labels["Wavelengths in file"] == "vacuum"


@pytest.mark.desktop
def test_info_window_shows_summary_and_header_tabs(app, tmp_path, monkeypatch):
    import tkinter as tk
    toplevel = tk.Toplevel

    def transparent(master):
        top = toplevel(master)
        top.attributes("-alpha", 0.0)  # keep test windows off the screen
        return top
    monkeypatch.setattr("cmfgen_viewer.desktop.info_window.tk.Toplevel", transparent)
    assert app.info_button.instate(["disabled"])
    path, _ = write_fits(tmp_path/"star.fits", resolution=22500)
    app.open_files([path]); app.root.update()
    assert app.info_button.instate(["!disabled"])
    window = app.show_info(); app.root.update()
    tabs = [window.notebook.tab(tab, "text") for tab in window.notebook.tabs()]
    assert tabs == ["Summary", "HDU 0", "HDU 1 SPECTRUM"]
    header = window.text_widgets[0]  # HDU 0; the Summary tab is not a text widget
    assert header.get("1.0", "end-1c") == fits_headers(path)[0][1]
    keywords = header.tag_ranges("keyword")
    assert header.get(keywords[0], keywords[1]) == "SIMPLE"
    strings = [header.get(a, b) for a, b in zip(header.tag_ranges("string")[::2], header.tag_ranges("string")[1::2])]
    assert "'HD 000000'" in strings
    window.notebook.select(window.notebook.tabs()[1]); window.copy()
    assert "SPEC_RES=                22500" in app.root.clipboard_get()
    window.top.destroy()
