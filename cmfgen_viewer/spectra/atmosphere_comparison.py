"""Common wavelength sampling and flux-conserving shell comparisons."""
from functools import lru_cache

import numpy as np

from . import flux_diagnostics
from .constants import LIGHT_SPEED_ANGSTROM_PER_10P15_HZ, LIGHT_SPEED_KM_PER_S
from .io import discover_final_spectrum_files, read_obs_vectors


def products(model):
    info = flux_diagnostics.available(model)
    if info:
        return info['spectrum'], info['revision']
    files = discover_final_spectrum_files(model, require_continuum=False)
    return (files['fin_files'][0].name, None) if files else (None, None)


@lru_cache(maxsize=12)
def _vectors(path, signature):
    # Keep the full native grid for narrow zooms, including flat continua.
    vectors, expected = read_obs_vectors(path)
    freq = np.asarray(vectors['continuum_frequencies'], dtype=float)
    flux = np.asarray(vectors['observed_intensity_janskys'], dtype=float)
    if (len(freq) < 2 or len(freq) != len(flux) or (expected and expected != len(freq))
            or not np.all(freq > 0) or not np.isfinite(flux).all()):
        raise ValueError("Incomplete spectrum")
    wave = LIGHT_SPEED_ANGSTROM_PER_10P15_HZ / freq
    if not np.all(np.diff(wave) > 0):
        raise ValueError("Incompatible frequency grid")
    return wave, flux


def _read(path):
    stat = path.stat()
    return _vectors(path, (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns))


def rebin_shells(radius, rows, edges):
    """Integrate across bin overlaps assuming uniform flux per unit radius.

    dFR is stored at the inner node of each interval. The outer boundary
    record has zero width and is assigned to the last physical shell.
    """
    if (rows.shape[1] != len(radius) or not np.all(np.diff(radius) > 0)
            or not np.all(np.diff(edges) > 0) or edges[0] > radius[0] or edges[-1] < radius[-1]):
        raise ValueError("Target grid must cover the native radial domain")
    cumulative = np.zeros_like(rows, dtype=float)
    cumulative[:, 1:] = np.cumsum(rows[:, :-1], axis=1)
    cumulative[:, -1] += rows[:, -1]
    return np.diff([np.interp(edges, radius, row) for row in cumulative], axis=1)


def formation_maps(models, revisions, limits, divisors):
    """Common bins include both inner and outer boundaries exactly."""
    waves = np.linspace(*limits, 201)
    native = [flux_diagnostics.contributions_at(m, rev, waves) for m, rev in zip(models, revisions)]
    grids = [item[0]/d for item, d in zip(native, divisors)]
    left, right = min(r[0] for r in grids), max(r[-1] for r in grids)
    span = np.log1p(1000*(right/left-1))
    edges = left*(1+np.expm1(np.linspace(0, span, 97))/1000)
    # Insert exact boundaries so a difference bin never straddles a domain edge.
    edges[0], edges[-1] = left, right
    edges = np.unique(np.r_[edges, grids[0][[0, -1]], grids[1][[0, -1]]])
    maps = []
    for r, (_, rows, bounds) in zip(grids, native):
        flux = rebin_shells(r, rows, edges)
        shares = 100 * flux / rows.sum(axis=1, keepdims=True)
        maps.append(dict(share=shares.tolist(), bounds=bounds,
                         start=int(edges.searchsorted(r[0])), stop=int(edges.searchsorted(r[-1]))))
    return dict(waves=waves.tolist(), edges=edges.tolist(), maps=maps)


def _display_indices(curves, size):
    if size <= 5000:
        return np.arange(size)
    # Preserve narrow extrema of both spectra AND their residual.
    groups = np.array_split(np.arange(size), 800)
    return np.unique([0, size-1, *(int(group[op(y[group])]) for group in groups
                                  for y in curves for op in (np.argmin, np.argmax))])


def compare_spectra(models, bounds, centre, speed, normalized, divisors, revisions):
    spectra, continua, names, current = [], [], [], []
    lo, hi = bounds
    for model in models:
        name, revision = products(model)
        if not name:
            raise ValueError("Both models need final spectra")
        names.append(name)
        current.append(revision)
        spectra.append(_read(model/'obs'/name))
        if normalized:
            continua.append(_read(model/'obs'/'obs_cont'))
    for wave, _ in spectra + continua:
        lo, hi = max(lo, wave[0]), min(hi, wave[-1])
    if not lo < hi:
        raise ValueError("No common wavelength coverage")
    coverage = [float(lo), float(hi)]
    if not lo <= centre <= hi:
        centre = (lo+hi)/2
    if speed:
        delta = centre*speed/LIGHT_SPEED_KM_PER_S
        lo, hi = max(lo, centre-delta), min(hi, centre+delta)
    grids = [x[(x >= lo) & (x <= hi)] for x, _ in spectra]
    if min(map(len, grids)) < 2:
        raise ValueError("Too few native samples. Widen the spectral interval.")
    x = np.unique(np.concatenate(grids))
    curves = []
    for i, (wave, flux) in enumerate(spectra):
        y = np.interp(x, wave, flux)
        if normalized:
            continuum = np.interp(x, *continua[i])
            if not np.all(continuum > 0):
                raise ValueError("Invalid continuum. Choose flux in Jy.")
            y /= continuum
        curves.append(y)
    curves.append(curves[1]-curves[0])
    idx = _display_indices(curves, len(x))
    result = dict(x=x[idx].tolist(), curves=[y[idx].tolist() for y in curves],
                  coverage=coverage, centre=centre, names=names, native=len(x))
    if speed and all(current):
        if current != revisions:
            result['warning'] = 'Diagnostics changed. Reload the comparison.'
        else:
            try:
                result['formation'] = formation_maps(models, current, (lo, hi), divisors)
            except (ValueError, OSError):
                result['warning'] = 'Could not align native diagnostics for this interval.'
    return result
