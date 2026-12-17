"""Desktop display transforms, min/max reduction and spectrum file loading."""
import numpy as np
import pytest

from cmfgen_viewer.spectra.constants import JY_TO_FLAMBDA_ANGSTROM_FACTOR
from cmfgen_viewer.spectra.display import DisplaySpectrum, DisplayTransform, minmax_reduce
from cmfgen_viewer.spectra.spectrum_files import display_name, is_cmfgen_spectrum, load_spectrum_file
from cmfgen_viewer.spectra.transforms import gaussian_broaden_by_velocity, reddening_scale
from cmfgen_viewer.spectra.wavelengths import air_to_vacuum, vacuum_to_air


@pytest.mark.parametrize("visible", [2201, 3299, 4400, 6599, 50000, 99999])
def test_reduction_reaches_both_edges_and_keeps_extremes(visible):
    rng = np.random.default_rng(1)
    x = np.arange(100000.)
    y = np.sin(x/50) + 0.1*rng.standard_normal(x.size)
    y[20000:20500] = np.nan
    xo, yo = minmax_reduce(x, y, 10, visible - 1, 1100)
    shown = y[9:min(visible, x.size - 1) + 1]
    assert xo[0] == 9 and xo[-1] == min(visible, x.size - 1)
    assert np.nanmax(yo) == np.nanmax(shown) and np.nanmin(yo) == np.nanmin(shown)
    assert np.all(np.diff(xo) > 0) and len(xo) <= 2*1100 + 2


def test_reduction_keeps_nan_gaps_and_small_ranges_unchanged():
    x = np.arange(10000.)
    y = np.ones_like(x)
    y[4000:6000] = np.nan
    xo, yo = minmax_reduce(x, y, 0, x[-1], 100)
    assert np.isnan(yo[(xo > 4100) & (xo < 5900)]).all()
    xs, ys = minmax_reduce(x, y, 100, 200, 100)
    assert xs[0] == 99 and xs[-1] == 201 and len(xs) == 103


def test_transform_matches_the_individual_operations():
    wavelength = np.geomspace(3000, 9000, 5000)
    flux = 1 + np.exp(-0.5*((wavelength - 6000)/5)**2)
    spectrum = DisplaySpectrum(wavelength, flux)
    transform = DisplayTransform(redshift=0.02, ebv=0.4, r_v=3.1, broadening_km_s=50, log_scale=1, offset=0.5)
    x, y = spectrum.evaluate(transform)
    assert np.allclose(x, wavelength*1.02)
    broadened = gaussian_broaden_by_velocity(wavelength, flux, 50)
    assert np.allclose(y, broadened*reddening_scale(x, 0.4)*10 + 0.5)
    # Cached stages give the same answer after other settings change and return.
    spectrum.evaluate(DisplayTransform(redshift=0.1, ebv=1.0, broadening_km_s=0))
    assert np.allclose(spectrum.evaluate(transform)[1], y)


def test_air_display_and_air_input_round_trip():
    wavelength = np.linspace(1500, 9000, 3000)  # crosses the 2000 Å convention cutoff
    flux = np.linspace(1, 2, wavelength.size)
    vacuum = DisplaySpectrum(wavelength, flux, "vacuum")
    x, y = vacuum.evaluate(DisplayTransform(), medium="air")
    assert np.all(np.diff(x) >= 0)
    assert np.allclose(np.sort(x), np.sort(vacuum_to_air(wavelength)))
    air = DisplaySpectrum(wavelength, flux, "air")
    assert np.allclose(air.vacuum, air_to_vacuum(wavelength))
    assert np.allclose(air.evaluate(DisplayTransform(), medium="air")[0], wavelength)


def test_median_normalization_and_invalid_transforms():
    spectrum = DisplaySpectrum([1000., 2000., 3000.], [2., 4., 6.])
    assert np.allclose(spectrum.evaluate(DisplayTransform(), normalize=True)[1], [0.5, 1, 1.5])
    with pytest.raises(ValueError):
        spectrum.evaluate(DisplayTransform(redshift=-1))
    with pytest.raises(ValueError):
        DisplayTransform.from_dict({"broadening_km_s": -1})
    with pytest.raises(ValueError):
        DisplaySpectrum([2., 1.], [1., 1.])


def write_obs(path, frequencies, janskys):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"Continuum Frequencies ({len(frequencies)})\n{' '.join(map(str, frequencies))}\n"
                    f"Observed intensity (Janskys)\n{' '.join(map(str, janskys))}\n")


def test_cmfgen_files_are_converted_to_flambda_on_a_vacuum_axis(tmp_path):
    path = tmp_path/"model_a"/"obs"/"obs_fin"
    # 10^15 Hz, descending. Flux falls with wavelength, so the reader's
    # short-wavelength floor trimming (shared with the web view) keeps all points.
    write_obs(path, [1.0, 0.75, 0.5], [4.0, 3.0, 2.0])
    spectrum = load_spectrum_file(path)
    assert spectrum.kind == "cmfgen" and spectrum.medium == "vacuum" and spectrum.name == "model_a/obs_fin"
    assert np.all(np.diff(spectrum.wavelength) > 0)
    expected = np.array([4.0, 3.0, 2.0])*JY_TO_FLAMBDA_ANGSTROM_FACTOR/spectrum.wavelength**2
    assert len(spectrum.wavelength) == 3
    assert np.allclose(spectrum.flux, expected)
    assert is_cmfgen_spectrum(tmp_path/"OBSFLUX") and is_cmfgen_spectrum(tmp_path/"obs_fin_10")
    assert not is_cmfgen_spectrum(tmp_path/"obs_fin.fits")
    assert display_name(tmp_path/"model_b"/"OBSFLUX") == "model_b/OBSFLUX"


def test_observed_text_spectrum_keeps_its_medium_and_rejects_photometry(tmp_path):
    path = tmp_path/"star.txt"
    path.write_text("# wavelength flux\n5002 1.0\n5000 2.0\n5001 1.5\n")
    spectrum = load_spectrum_file(path)
    assert spectrum.kind == "observed" and spectrum.medium == "air"
    assert list(spectrum.wavelength) == [5000, 5001, 5002] and list(spectrum.flux) == [2.0, 1.5, 1.0]
    assert load_spectrum_file(path, medium="vacuum").medium == "vacuum"
    with pytest.raises(ValueError):
        load_spectrum_file(tmp_path/"missing.txt")


@pytest.mark.parametrize("medium", ["air", "vacuum"])
@pytest.mark.parametrize("normalize", [False, True])
def test_overlays_are_drawn_as_their_spectrum(medium, normalize):
    wavelength = np.linspace(4000.0, 5000.0, 2001)
    flux = 1e-13*(1 + 0.2*np.sin(wavelength/50))
    spectrum = DisplaySpectrum(wavelength, flux, "air")
    transform = DisplayTransform(redshift=0.001, ebv=0.4, log_scale=0.5, offset=1e-14)
    shown = spectrum.evaluate(transform, medium=medium, normalize=normalize)
    # A curve equal to the spectrum on part of its axis lands on the spectrum.
    part = slice(500, 900)
    x, y = spectrum.overlay(wavelength[part], flux[part], transform, source_medium="air", medium=medium,
                            normalize=normalize)
    assert np.allclose(x, shown[0][part], rtol=1e-12) and np.allclose(y, shown[1][part], rtol=1e-10)
