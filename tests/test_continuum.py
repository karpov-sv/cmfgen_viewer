"""Continuum fitting and normalization (spectra.continuum)."""
import numpy as np
import pytest

from cmfgen_viewer.spectra.continuum import (continuum_settings, fit_continuum, normalize_spectrum,
                                             parse_intervals)
from cmfgen_viewer.spectra.spectrum_files import SpectrumFile


def synthetic(noise=0.01, seed=1):
    x = np.linspace(4000, 7000, 30000)
    continuum = 1e-13*(1 + 0.3*np.sin(x/800))
    profile = (1 - 0.6*np.exp(-0.5*((x - 4861)/5)**2) - 0.4*np.exp(-0.5*((x - 6563)/8)**2)
               + 0.5*np.exp(-0.5*((x - 5800)/10)**2))
    flux = continuum*profile*(1 + noise*np.random.default_rng(seed).standard_normal(x.size))
    return x, flux, continuum


@pytest.mark.parametrize("settings", [{}, {"method": "polynomial", "order": 5}, {"exclusions": "5750, 5850"},
                                      {"knot_spacing": 100, "exclusions": "5750, 5850"}])
def test_clipped_fits_recover_the_continuum_under_lines(settings):
    x, flux, continuum = synthetic()
    result = fit_continuum(x, flux, settings)
    assert np.max(np.abs(result["continuum"]/continuum - 1)) < 0.005
    # Absorption cores are rejected by the clipping.
    assert not result["used"][np.argmin(np.abs(x - 4861))]
    assert result["iterations"] >= 1


def test_windows_limit_the_fit_and_the_continuum_is_flat_beyond_them():
    x, flux, continuum = synthetic()
    result = fit_continuum(x, flux, {"windows": "4100, 4500\nred, 5000, 5500\n6000, 6400\n6700, 6900"})
    inside = (x >= 4100) & (x <= 6900)
    assert np.max(np.abs(result["continuum"][inside]/continuum[inside] - 1)) < 0.005
    assert not result["candidates"][(x > 4500) & (x < 5000)].any()
    edge = x < 4100
    assert np.ptp(result["continuum"][edge]) == 0  # held at its value at the first window


def test_windows_in_gaps_without_data_and_noiseless_data_still_fit():
    x = np.concatenate([np.linspace(4000, 4100, 50), np.linspace(6000, 6100, 50)])
    flux = 2 + 0.001*x
    result = fit_continuum(x, flux, {"knot_spacing": 10})
    assert np.allclose(result["continuum"], flux, rtol=1e-6)


def test_normalize_spectrum_divides_flux_and_errors():
    x, flux, _ = synthetic(noise=0)
    spectrum = SpectrumFile(path=None, name="star.fits", kind="observed", wavelength=x, flux=flux, medium="air",
                            flux_mode="absolute", flux_err=flux*0.01)
    normalized = normalize_spectrum(spectrum, {"exclusions": "4800, 4920\n5700, 5900\n6500, 6620"})
    assert normalized.name == "star.fits (normalized)" and normalized.flux_mode == "normalized"
    continuum_region = (x > 5000) & (x < 5600)
    assert np.allclose(normalized.flux[continuum_region], 1, atol=1e-3)
    assert np.allclose(normalized.flux_err, normalized.flux*0.01)


def test_settings_are_checked():
    assert continuum_settings({"order": "4", "low_reject": "1.5"})["order"] == 4
    for bad, message in (({"method": "magic"}, "Unknown"), ({"order": 2.5}, "whole"),
                         ({"knot_spacing": -1}, "Knot"), ({"high_reject": 0}, "positive"),
                         ({"windows": "4000, 4100\n4200"}, "Windows line 2"),
                         ({"exclusions": "5, 4"}, "Exclusions line 1")):
        with pytest.raises(ValueError, match=message):
            continuum_settings(bad)
    assert [row["label"] for row in parse_intervals("a, 1, 3\n2, 4")] == ["a", "2–4 Å"]  # overlaps allowed
    with pytest.raises(ValueError, match="at least"):
        fit_continuum(np.arange(100.0) + 1, np.ones(100), {"windows": "1, 5"})
