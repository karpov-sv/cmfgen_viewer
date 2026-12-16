"""Numerical equivalence and regression checks for optimized fitting paths."""

import numpy as np
import pytest
from scipy.ndimage import gaussian_filter1d

from cmfgen_viewer.spectra import transforms
from cmfgen_viewer.spectra.fitting import fit_model_to_observed, sample_model_on_observed_grid


@pytest.mark.parametrize("sigma", [0.4, 16, 17, 100, 267])
@pytest.mark.parametrize("signed", [False, True])
def test_fft_matches_direct_kernel_and_nearest_edges(sigma, signed):
    flux = np.random.default_rng(19).uniform(0.1, 2, 5000)
    flux[:10], flux[-10:] = 10, 0.001
    if signed:
        flux -= 1
    expected = gaussian_filter1d(flux, sigma, mode="nearest", truncate=4)
    actual = transforms._smooth_gaussian(flux, sigma)
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-14)


@pytest.mark.parametrize("uniform", [False, True])
@pytest.mark.parametrize("mode", ["both", "normalized"])
def test_prepared_transform_matches_public_transform(uniform, mode):
    wave = np.geomspace(900, 25000, 30000) if uniform else np.linspace(900, 25000, 30000)
    flux = (5000 / wave) ** 3 * (1 + 0.2 * np.sin(wave / 13))
    prepared = transforms.PreparedSpectrumTransform(wave, flux, mode)
    for sigma, ebv, shift in [(0, 0, 0), (100, 0.2, -0.01), (800, 1.5, 0.02)]:
        args = dict(redshift=shift, broadening_km_s=sigma, ebv=ebv, distance_kpc=2, normalization=3)
        expected = transforms._apply_transform_arrays(wave, flux, mode=mode, **args)
        actual = prepared(**args)
        np.testing.assert_array_equal(actual[0], expected[0])
        np.testing.assert_allclose(actual[1], expected[1], rtol=2e-10, atol=1e-14)


@pytest.mark.parametrize("signed", [False, True])
@pytest.mark.parametrize("mode", ["both", "normalized"])
def test_nonuniform_broadening_geometry_is_reused_across_redshifts(monkeypatch, signed, mode):
    wave = np.linspace(3000, 25000, 30000)
    flux = (5000 / wave) ** 3 * (1 + 0.2 * np.sin(wave / 13))
    if signed:
        flux -= 1
    flux[0], flux[-1] = 10, 1e-30
    cases = [dict(redshift=z, broadening_km_s=sigma, ebv=ebv, distance_kpc=2)
             for z, sigma, ebv in [(-0.2, 20, 0), (0, 200, .2), (.7, 800, 1.5), (0, 100, 1)]]
    expected = [transforms._apply_transform_arrays(wave, flux, mode=mode, **args) for args in cases]
    prepared = transforms.PreparedSpectrumTransform(wave, flux, mode)
    builds = []
    original = transforms._PreparedBroadeningGeometry

    def tracked(*args):
        builds.append(1)
        return original(*args)

    def unexpected(*args, **kwargs):
        raise AssertionError("Prepared broadening must reuse interpolation mappings")

    monkeypatch.setattr(transforms, "_PreparedBroadeningGeometry", tracked)
    # Normalized mode has no extinction interpolation; broadening needs none.
    if mode == "normalized":
        monkeypatch.setattr(np, "interp", unexpected)
    for args, reference in zip(cases, expected):
        actual = prepared(**args)
        np.testing.assert_array_equal(actual[0], reference[0])
        np.testing.assert_allclose(actual[1], reference[1], rtol=2e-10, atol=1e-12)
    assert len(builds) == 1


@pytest.mark.parametrize("pixel_sigma", [.149, .15, .151, .375, 16.125, 100.125])
@pytest.mark.parametrize("redshift", [-.2, .7])
def test_prepared_nonuniform_broadening_matches_discrete_kernel_boundaries(pixel_sigma, redshift):
    wave = np.linspace(4000, 6000, 10000)
    flux = np.ones(wave.size)
    flux[200:203] = [0, 100, 0]
    shifted = wave * (1 + redshift)
    step = (np.log(shifted[-1]) - np.log(shifted[0])) / (wave.size - 1)
    sigma = pixel_sigma * step * transforms.LIGHT_SPEED_KM_PER_S
    args = dict(redshift=redshift, broadening_km_s=sigma, ebv=0, distance_kpc=1)
    expected = transforms._apply_transform_arrays(wave, flux, mode="normalized", **args)
    actual = transforms.PreparedSpectrumTransform(wave, flux, "normalized")(**args)
    np.testing.assert_allclose(actual[1], expected[1], rtol=2e-10, atol=1e-12)


def test_zero_width_trials_do_not_prepare_broadening_geometry():
    wave = np.linspace(3000, 25000, 10000)
    prepared = transforms.PreparedSpectrumTransform(wave, np.ones_like(wave), "both")
    prepared(redshift=0, broadening_km_s=0, ebv=.5, distance_kpc=1)
    assert prepared.broadening_geometry is None


def test_reddening_basis_cache_is_bounded_and_reused(monkeypatch):
    wave = np.geomspace(3000, 25000, 10000)
    original = transforms.reddening_exponent
    calls = []

    def tracked(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(transforms, "reddening_exponent", tracked)
    prepared = transforms.PreparedSpectrumTransform(wave, np.ones_like(wave), "both")
    for ebv in (0, 0.1, 0.2, 1):
        prepared(redshift=0, broadening_km_s=0, ebv=ebv, distance_kpc=1)
    assert len(calls) == 1
    for z in np.linspace(0.001, 0.01, 8):
        prepared(redshift=z, broadening_km_s=0, ebv=0.1, distance_kpc=1)
    assert len(prepared.shift_cache) == 4


@pytest.mark.parametrize("mode", ["both", "normalized"])
@pytest.mark.parametrize("shift", [-0.02, 0, 0.02])
def test_sparse_unbroadened_sampling_preserves_interpolation_and_coverage(mode, shift):
    wave = np.geomspace(3000, 25000, 212027)
    flux = (5000 / wave) ** 3 * (1 + 0.4 * np.sin(wave / 3))
    observed = np.concatenate(([2800], np.linspace(3360, 10200, 343), [25000, 27000]))
    prepared = transforms.PreparedSpectrumTransform(wave, flux, mode)
    args = dict(redshift=shift, ebv=1.5, distance_kpc=2, normalization=1.3)
    full = transforms._apply_transform_arrays(wave, flux, mode=mode, broadening_km_s=0, **args)
    expected = np.interp(observed, *full, left=np.nan, right=np.nan)
    actual = prepared.sample_unbroadened(observed, **args)
    np.testing.assert_allclose(actual, expected, rtol=1e-13, atol=0, equal_nan=True)
    assert prepared.is_unbroadened(0)
    assert prepared.is_unbroadened(0.1)
    assert not prepared.is_unbroadened(20)
    assert not prepared.is_unbroadened(-1)


@pytest.mark.parametrize("photometry", [False, True])
@pytest.mark.parametrize("shift", [-0.02, 0, 0.02])
def test_cropping_preserves_observations_at_extreme_bounds(photometry, shift):
    wave = np.geomspace(3000, 25000, 60000)
    flux = (5000 / wave) ** 3 * (1 + 0.4 * np.sin(wave / 3))
    observed = np.linspace(3360, 10200, 343)
    widths = np.linspace(100, 500, 343) if photometry else None
    bounds = {"redshift": (-0.02, 0.02), "broadening_km_s": (0, 800)}
    x, y = transforms.crop_model_for_fit(wave, flux, observed, widths, bounds)
    assert len(x) < 0.65 * len(wave)
    assert np.all(np.isin(x, wave))  # No new samples or downsampling.
    args = dict(redshift=shift, broadening_km_s=800, ebv=0.3, distance_kpc=1)
    full = transforms.PreparedSpectrumTransform(wave, flux, "both")(**args)
    cropped = transforms.PreparedSpectrumTransform(x, y, "both")(**args)
    expected = sample_model_on_observed_grid(*full, observed, widths)
    actual = sample_model_on_observed_grid(*cropped, observed, widths)
    np.testing.assert_allclose(actual, expected, rtol=2e-11, atol=1e-14)


def test_crop_keeps_nonuniform_grids_and_true_model_edges():
    wave = np.linspace(4000, 6000, 1000)
    flux = np.ones_like(wave)
    x, y = transforms.crop_model_for_fit(wave, flux, np.array([4500, 5000]), None, {})
    assert x is wave and y is flux
    wave = np.geomspace(4000, 6000, 1000)
    x, _ = transforms.crop_model_for_fit(wave, flux, np.array([3000, 7000]), None, {})
    np.testing.assert_array_equal(x, wave)


@pytest.mark.parametrize("medium", ["air", "vacuum"])
@pytest.mark.parametrize("shift", [-0.02, 0, 0.02])
@pytest.mark.parametrize("sigma", [0, 0.1, 20, 800])
def test_normalized_fit_limits_nonuniform_work_without_changing_lattice(medium, shift, sigma):
    # Published BOSZ rounding and conversion both make its log grid nonuniform.
    wave = transforms.air_to_vacuum(np.round(np.geomspace(500, 320000, 100000), 4))
    flux = 1 + .4 * np.sin(wave / 3)
    observed = np.r_[np.linspace(4297, 4909, 311), np.linspace(6497, 6628, 101)]
    limits = transforms.air_to_vacuum(observed[[0, -1]]) if medium == "air" else observed[[0, -1]]
    bounds = {"redshift": (-.02, .02), "broadening_km_s": (0, 800)}
    full = transforms.PreparedSpectrumTransform(wave, flux, "normalized", medium)
    limited = transforms.PreparedSpectrumTransform(
        wave, flux, "normalized", medium, observed_range=tuple(limits), fit_bounds=bounds,
    )
    args = dict(redshift=shift, broadening_km_s=sigma, ebv=0, distance_kpc=1)
    expected = sample_model_on_observed_grid(*full(**args), observed)
    result = limited(**args)
    actual = sample_model_on_observed_grid(*result, observed)
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-13)
    assert result[0].size < wave.size / 10
    assert limited.broadening_geometry.to_log.left.size < wave.size / 10
    # Keep every original sample in the output interval, with no resampling.
    np.testing.assert_array_equal(limited.wavelength[limited.output_slice], wave[limited.output_slice])


@pytest.mark.parametrize("limits", [(450, 1000), (300000, 350000), (450, 350000)])
def test_limited_nonuniform_broadening_keeps_true_edges_and_missing_coverage(limits):
    wave = np.linspace(500, 320000, 50000)
    flux = np.ones_like(wave)
    flux[:3], flux[-3:] = 10, .01
    observed = np.linspace(*limits, 101)
    bounds = {"redshift": (-.02, .02), "broadening_km_s": (0, 800)}
    args = dict(redshift=-.02, broadening_km_s=800, ebv=0, distance_kpc=1)
    full = transforms.PreparedSpectrumTransform(wave, flux, "normalized")(**args)
    limited = transforms.PreparedSpectrumTransform(
        wave, flux, "normalized", observed_range=limits, fit_bounds=bounds,
    )(**args)
    expected = sample_model_on_observed_grid(*full, observed)
    actual = sample_model_on_observed_grid(*limited, observed)
    np.testing.assert_allclose(actual, expected, rtol=2e-12, atol=2e-13, equal_nan=True)


@pytest.mark.parametrize("sigma", [0, 200])
def test_absolute_broadening_can_leave_zero_initial_guess(sigma):
    wave = np.geomspace(4000, 6000, 30000)
    flux = 1e6 * (1 - 0.6 * np.exp(-0.5 * ((wave - 5000) / 1.5) ** 2))
    transformed = transforms._apply_transform_arrays(
        wave, flux, mode="both", redshift=0, broadening_km_s=sigma, ebv=0, distance_kpc=1,
    )
    observed_x = np.linspace(4800, 5200, 401)
    observed = {"wavelength": observed_x.tolist(),
                "flux": (np.interp(observed_x, *transformed) * 2e-20).tolist(), "flux_mode": "absolute"}
    params, metrics, error = fit_model_to_observed(
        {}, {}, observed, mode="both", prepared_model=(wave, flux), absolute_scale_mode="free",
        initial_params={"broadening_km_s": 0},
        bounds_override={"redshift": (0, 0), "ebv": (0, 0), "broadening_km_s": (0, 800)},
    )
    assert error is None
    assert params["normalization"] == pytest.approx(2e-20, rel=1e-5, abs=0)
    assert params["broadening_km_s"] == pytest.approx(sigma, rel=0.01, abs=1)
    assert metrics["points"] == len(observed_x)


@pytest.mark.parametrize("sigma", [0, 800])
def test_optimized_absolute_fit_recovers_reddening_and_normalization(sigma):
    wave = np.geomspace(3000, 25000, 60000)
    flux = 1e6 * (5000 / wave) ** 3 * (1 + 0.2 * np.sin(wave / 13))
    full = transforms._apply_transform_arrays(
        wave, flux, mode="both", redshift=0.01, broadening_km_s=sigma, ebv=0.2, distance_kpc=1,
    )
    observed_x = np.linspace(3400, 10000, 343)
    observed = {"wavelength": observed_x.tolist(), "flux_mode": "absolute",
                "flux": (np.interp(observed_x, *full) * 2e-20).tolist()}
    params, _, error = fit_model_to_observed(
        {}, {}, observed, mode="both", prepared_model=(wave, flux), absolute_scale_mode="free",
        bounds_override={"redshift": (0.01, 0.01), "ebv": (0, 3), "broadening_km_s": (sigma, sigma)},
    )
    assert error is None
    assert params["ebv"] == pytest.approx(0.2, abs=1e-6)
    assert params["normalization"] == pytest.approx(2e-20, rel=1e-6, abs=0)


def uneven_spectrum():
    """CMFGEN-like sampling: 2 km/s across three lines, 300 km/s between them."""
    c = transforms.LIGHT_SPEED_KM_PER_S
    coarse = np.exp(np.arange(np.log(3500), np.log(8000), 300 / c))
    fine = [np.exp(np.arange(np.log(center - 40), np.log(center + 40), 2 / c)) for center in (4861.3, 5875.6, 6562.8)]
    wave = np.unique(np.concatenate([coarse, *fine]))
    flux = 1 - sum(0.6 * np.exp(-0.5 * ((wave - center) / 1.5) ** 2) for center in (4861.3, 5875.6, 6562.8))
    return wave, flux


def dense_reference(wave, flux, sigma, step_km_s=0.25):
    log_wave = np.log(wave)
    grid = np.arange(log_wave[0], log_wave[-1], step_km_s / transforms.LIGHT_SPEED_KM_PER_S)
    smoothed = gaussian_filter1d(np.interp(grid, log_wave, flux), sigma / step_km_s, mode="nearest", truncate=4)
    return np.interp(log_wave, grid, smoothed)


@pytest.mark.parametrize("sigma", [10, 50, 200])
def test_uneven_spectra_broaden_on_their_fine_spacing(sigma):
    # A lattice at the mean spacing (~40 km/s here) skipped small sigma and
    # smeared the lines; the fine-spacing lattice stays within ~1% of the effect.
    wave, flux = uneven_spectrum()
    expected = dense_reference(wave, flux, sigma)
    actual = transforms.gaussian_broaden_by_velocity(wave, flux, sigma)
    effect = np.max(np.abs(expected - flux))
    assert np.max(np.abs(actual - expected)) < 0.015 * effect
    prepared = transforms.PreparedSpectrumTransform(wave, flux, "normalized")
    assert not prepared.is_unbroadened(sigma)
    shifted = prepared(redshift=0.001, broadening_km_s=sigma, ebv=0, distance_kpc=1)
    public = transforms._apply_transform_arrays(wave, flux, mode="normalized", redshift=0.001,
                                                broadening_km_s=sigma, ebv=0, distance_kpc=1)
    np.testing.assert_allclose(shifted[1], public[1], rtol=2e-10, atol=1e-12)


def test_broadening_lattice_keeps_even_axes_and_bounds_uneven_ones():
    wave, _ = uneven_spectrum()
    log_wave = np.log(wave)
    span, fine = log_wave[-1] - log_wave[0], transforms.broadening_fine_log_step(log_wave)
    # Steps double with sigma, at or below sigma/5, so a fit needs few lattices.
    def step_km_s(sigma):
        size = transforms.broadening_lattice_size(span, wave.size, fine, sigma)
        return span / (size - 1) * transforms.LIGHT_SPEED_KM_PER_S

    assert [round(step_km_s(sigma)) for sigma in (0, 10, 20, 40, 41, 80)] == [2, 2, 4, 8, 8, 16]
    assert round(step_km_s(10_000)) == round(span / (wave.size - 1) * transforms.LIGHT_SPEED_KM_PER_S)  # never above the mean
    even = np.geomspace(3000, 25000, 10000)
    for sigma in (0, 50, 800):
        assert transforms.broadening_lattice_size(np.log(even[-1] / even[0]), even.size,
                                                  transforms.broadening_fine_log_step(np.log(even)), sigma) == even.size
    assert transforms.broadening_log_step(even) == pytest.approx(np.log(even[-1] / even[0]) / (even.size - 1))
    assert transforms.broadening_log_step(wave) * transforms.LIGHT_SPEED_KM_PER_S == pytest.approx(2, rel=0.01)
