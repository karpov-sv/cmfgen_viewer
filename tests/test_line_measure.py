"""Line measurements (spectra.line_measure)."""
import csv
import io
import math

import numpy as np
import pytest

from cmfgen_viewer.spectra.line_measure import gaussian_profile, measure_line, measurements_csv

H_BETA = [{"label": "Hβ", "wavelength": 4861.33}, {"label": "far", "wavelength": 5000.0}]


def line(depth, sigma=3.0, center=4862.4, noise=0.0, slope=0.001, seed=2):
    x = np.linspace(4800, 4920, 1200)
    continuum = 2e-13*(1 + slope*(x - 4860))
    flux = continuum*(1 - depth*np.exp(-0.5*((x - center)/sigma)**2))
    flux *= 1 + noise*np.random.default_rng(seed).standard_normal(x.size)
    return x, flux


def test_noiseless_absorption_line_matches_analytic_values():
    x, flux = line(0.6)
    result = measure_line(x, flux, 4830, 4895, lines=H_BETA)
    ew = 0.6*3*math.sqrt(2*math.pi)
    assert result["continuum"] == "linear" and result["ew"] == pytest.approx(ew, rel=1e-3)
    assert result["centroid"] == pytest.approx(4862.4, abs=0.01)
    assert result["fwhm"] == pytest.approx(3*2.35482, rel=2e-3)
    assert result["extremum"] == pytest.approx(0.4, abs=1e-3)
    assert result["line_label"] == "Hβ"
    assert result["velocity"] == pytest.approx(299792.458*(4862.4/4861.33 - 1), rel=1e-3)
    assert result["line_flux"] < 0
    gauss = result["gaussian"]
    assert gauss["center"] == pytest.approx(4862.4, abs=1e-3) and gauss["depth"] == pytest.approx(0.6, rel=1e-3)
    assert gauss["ew"] == pytest.approx(ew, rel=1e-3) and gauss["velocity"] == pytest.approx(result["velocity"], abs=1)


def test_noisy_emission_line_gets_negative_width_and_errors():
    x, flux = line(-0.8, noise=0.01)
    result = measure_line(x, flux, 4830, 4895, lines=H_BETA, gaussian=True)
    ew = -0.8*3*math.sqrt(2*math.pi)
    assert result["ew"] == pytest.approx(ew, abs=4*result["ew_err"])
    assert 0.01 < result["ew_err"] < 0.1
    assert result["extremum"] > 1.7 and result["gaussian"]["depth"] < 0
    # Given flux errors are used instead of the edge scatter.
    with_errors = measure_line(x, flux, 4830, 4895, flux_err=0.02*flux, gaussian=False)
    assert with_errors["ew_err"] == pytest.approx(2*result["ew_err"], rel=0.3)
    assert with_errors["gaussian"] is None


def test_normalized_spectra_use_a_unit_continuum():
    x, flux = line(0.5, slope=0)
    normalized = flux/2e-13
    result = measure_line(x, normalized, 4850, 4875, flux_mode="normalized")
    assert result["continuum"] == "unity" and result["line_flux"] is None
    # The narrow range cuts the wings; a straight line through its ends would cut more.
    linear = measure_line(x, normalized, 4850, 4875, flux_mode="normalized", continuum="linear")
    assert result["ew"] > linear["ew"] > 0
    assert result["line_label"] is None and result["velocity"] is None  # no reference line given


def test_bad_ranges_are_refused():
    x, flux = line(0.5)
    with pytest.raises(ValueError, match="five samples"):
        measure_line(x, flux, 4850, 4850.2)
    with pytest.raises(ValueError, match="not positive"):
        measure_line(x, -flux, 4830, 4895)
    with pytest.raises(ValueError, match="Unknown"):
        measure_line(x, flux, 4830, 4895, continuum="magic")


def test_measurements_as_csv():
    x, flux = line(0.6)
    result = measure_line(x, flux, 4830, 4895, lines=H_BETA)
    text = measurements_csv([{**result, "spectrum": "star.fits", "medium": "air"}])
    rows = list(csv.DictReader(io.StringIO(text)))
    assert rows[0]["spectrum"] == "star.fits" and rows[0]["line"] == "Hβ" and rows[0]["medium"] == "air"
    assert float(rows[0]["ew_A"]) == pytest.approx(result["ew"])
    assert float(rows[0]["gauss_fwhm_A"]) == pytest.approx(result["gaussian"]["fwhm"])


def test_gaussian_profiles_follow_the_measured_continuum():
    x, flux = line(0.6)
    result = measure_line(x, flux, 4830, 4895)
    wavelength, profile, level = gaussian_profile(result, points=200)
    assert wavelength[0] == 4830 and wavelength[-1] == 4895
    assert np.allclose(profile, np.interp(wavelength, x, flux), rtol=2e-3)
    assert np.allclose(level, 2e-13*(1 + 0.001*(wavelength - 4860)), rtol=1e-3)
    normalized = measure_line(x, flux/(2e-13*(1 + 0.001*(x - 4860))), 4830, 4895, flux_mode="normalized")
    assert np.allclose(gaussian_profile(normalized)[2], 1)
    assert gaussian_profile(measure_line(x, flux, 4830, 4895, gaussian=False)) is None
    assert gaussian_profile({**result, "continuum_line": None}) is None  # saved before lines were stored
