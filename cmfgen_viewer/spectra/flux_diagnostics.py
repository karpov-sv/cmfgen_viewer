"""Match CMF_FLUX observer-frame direct records to their native spectrum."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from functools import lru_cache
import hashlib
from pathlib import Path

import numpy as np

from ..formats.direct_access import read_direct_info
from ..model.validation import rvtj_vector
from .constants import LIGHT_SPEED_ANGSTROM_PER_10P15_HZ as C
from .constants import LIGHT_SPEED_KM_PER_S
from .io import read_obs_vectors

SPECTRUM = "obs_fin_10"
MATRICES = ("dFR_DATA", "dFR_DATA_INFO", "IP_DATA", "IP_DATA_INFO")
FILES = (*MATRICES, "PHOTOSPHERIC_RADIUS")


def _stamp(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe {path.name}")
    info = path.stat()
    return info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino


def _records(folder, name):
    """Read the layout written by OBS_FRAME_SUB_V9, using Fortran record numbers."""
    path = folder / name
    sidecar = folder / (name + "_INFO")
    size = _stamp(path)[0]
    if _stamp(sidecar)[0] > 65536:
        raise ValueError(f"Oversized {sidecar.name}")
    info = read_direct_info(sidecar)
    if not info or info["int_size"] not in (4, 8) or info["word_size"] not in (4, 8):
        raise ValueError(f"Unsupported {sidecar.name}")
    endian = "<" if info["little_endian"] else ">"
    word = np.dtype(endian + "f" + str(info["word_size"]))
    stride = info["unit_size"] * info["recl"]
    n = info["nd"]
    if not 2 <= n <= 100000 or stride != word.itemsize * (n + 1) or size % stride:
        raise ValueError(f"Invalid record size for {name}")
    with path.open("rb") as stream:
        stream.seek(2 * stride)
        start, count, points = np.fromfile(stream, endian + "i" + str(info["int_size"]), 3).tolist()
    # Record 5 holds radii or impact parameters. IP also has a record of mu.
    offset = start + int(name == "IP_DATA")
    if start != 5 or points != n or count < 2 or offset + count != size // stride:
        raise ValueError(f"Incomplete or incompatible {name}")
    records = np.memmap(path, dtype=word, mode="r", shape=(offset + count, n + 1))
    return records[start - 1, :-1], records[offset:]


def validate_diagnostics(folder: Path, spectrum: Path, rvtj: Path, *, require_summary=True):
    """Validate complete grids and compare shell sums with the printed Jy vector."""
    vectors, _ = read_obs_vectors(spectrum)
    frequencies = vectors["continuum_frequencies"]
    flux = vectors["observed_intensity_janskys"]
    r, shells = _records(folder, "dFR_DATA")
    p, rays = _records(folder, "IP_DATA")
    if len(flux) != len(frequencies) or not np.all(frequencies > 0):
        raise ValueError("Invalid observer spectrum")
    radius = rvtj_vector(rvtj.read_text(), "Radius", len(r))
    if (not np.allclose(r, radius, rtol=1e-6, atol=0)
            or not np.all(np.diff(r) < 0) or not r[-1] > 0):
        raise ValueError("dFR_DATA does not match the RVTJ radius grid")
    if not np.isfinite(p).all() or p[0] < 0 or not np.all(np.diff(p) > 0):
        raise ValueError("Invalid IP_DATA impact parameters")
    if require_summary and not _stamp(folder / "PHOTOSPHERIC_RADIUS")[0]:
        raise ValueError("Empty PHOTOSPHERIC_RADIUS")
    for data in (shells, rays):
        if (len(data) != len(frequencies) or not np.all(np.diff(data[:, -1]) < 0)
                or not np.allclose(data[:, -1], frequencies, rtol=1e-6, atol=0)):
            raise ValueError("Diagnostic frequencies do not match OBSFRAME")
        for i in range(0, len(data), 2048):
            block = data[i:i+2048, :-1]
            if not np.isfinite(block).all():
                raise ValueError("Nonfinite observer diagnostic")
            if data is shells and not np.allclose(block.sum(axis=1), flux[i:i+len(block)],
                                                  rtol=1e-3, atol=1e-12):
                raise ValueError("Radial contributions do not reproduce OBSFRAME")
    return {"minimum": _wave(shells[0]), "maximum": _wave(shells[-1])}


@lru_cache(maxsize=64)
def _match(folder, spectrum, rvtj, signature):
    """Cache both matches and misses. Only re-read large files after a change."""
    try:
        bounds = validate_diagnostics(folder, spectrum, rvtj, require_summary=False)
    except (ValueError, OSError):
        return None
    revision = hashlib.sha256(repr((spectrum.name, signature)).encode()).hexdigest()
    return {**bounds, "spectrum": spectrum.name, "folder": folder, "revision": revision}


def available(model):
    """Discover native files without requiring any runner metadata or writing a cache."""
    obs = model / "obs"
    rvtj = model / "RVTJ"
    # Also read the former runner layout when there are no native files.
    folder = obs if (obs / "dFR_DATA").exists() else obs / "diagnostics_10"
    try:
        if folder.is_symlink():
            return None
        signature = tuple(_stamp(folder / name) for name in MATRICES) + (_stamp(rvtj),)
        candidates = sorted(obs.glob("obs_fin*"), key=lambda p: (p.name != SPECTRUM, p.name))
    except (OSError, ValueError):
        return None
    for spectrum in candidates:
        try:
            info = _match(folder, spectrum, rvtj, (*signature, _stamp(spectrum)))
        except (OSError, ValueError):
            continue
        if info:
            return info
    return None


def _matching(model, wavelength, revision):
    info = available(model)
    if not info or not info["minimum"] <= wavelength <= info["maximum"]:
        raise ValueError("Missing or out-of-range diagnostics")
    if revision is not None and revision != info["revision"]:
        raise ValueError("The diagnostic set has changed since this page was opened")
    return info


def _radii(r, row):
    """First inward crossings, interpolated as in OBS_FRAME_SUB_V9."""
    total = row.sum(dtype=float)
    if total <= 0 or np.any(row < 0):
        return None
    cumulative = np.cumsum(row, dtype=float) / total
    levels = np.array([.9, .5, .1])
    i = np.searchsorted(cumulative, levels)
    prior = np.maximum(0, i-1)
    before = np.where(i, cumulative[prior], 0)
    fraction = (levels-before)/(cumulative[i]-before)
    return ((r[prior]+fraction*(r[i]-r[prior])) / r[-1]).tolist()


def _nearest(shells, wavelength):
    # Binary search the strided, descending frequency column without copying it.
    hi = bisect_left(shells, wavelength, key=_wave)
    candidates = range(max(0, hi-1), min(len(shells), hi+1))
    return min(candidates, key=lambda j: abs(_wave(shells[j]) - wavelength))


def _wave(record):
    return C / float(record[-1])


def spectral_window(model, wavelength, speed, *, revision=None):
    """Bounded selection of native dFR records, retaining the line centre."""
    info = _matching(model, wavelength, revision)
    if not 0 < speed <= 30000:
        raise ValueError("Invalid velocity span")
    r, shells = _records(info["folder"], "dFR_DATA")

    delta = wavelength * speed / LIGHT_SPEED_KM_PER_S
    start = bisect_left(shells, wavelength-delta, key=_wave)
    stop = bisect_right(shells, wavelength+delta, key=_wave)
    if stop-start < 2:
        raise ValueError("Too few wavelength samples")
    count = min(stop-start, 480, max(2, 100000 // len(r)))
    indices = np.linspace(start, stop-1, count).round().astype(int)
    centre = _nearest(shells, wavelength)
    indices = np.union1d(indices, [centre])
    rows = shells[indices, :-1].astype(float)
    if not np.isfinite(rows).all() or available(model) != info:
        raise ValueError("Invalid or changing diagnostic records")
    return dict(waves=[_wave(shells[i]) for i in indices], radius=(r[::-1]/r[-1]).tolist(),
                flux=rows.sum(axis=1).tolist(), shells=rows[:, ::-1].tolist(),
                radii=[_radii(r, row) for row in rows], native_count=int(stop-start))


def sample(model, wavelength, *, revision=None):
    """Read one observer frequency without loading either matrix into memory."""
    info = _matching(model, wavelength, revision)
    folder = info["folder"]
    r, shells = _records(folder, "dFR_DATA")
    p, rays = _records(folder, "IP_DATA")
    i = _nearest(shells, wavelength)
    if len(rays) != len(shells) or not np.isclose(rays[i, -1], shells[i, -1], rtol=1e-7, atol=0):
        raise ValueError("Inconsistent diagnostic records")
    row, intensity = shells[i, :-1], rays[i, :-1]
    if not np.isfinite(row).all() or not np.isfinite(intensity).all() or available(model) != info:
        raise ValueError("Invalid or changing diagnostic records")
    return dict(wavelength=_wave(shells[i]), flux=float(row.sum(dtype=float)), radii=_radii(r, row),
                radius=(r[::-1] / r[-1]).tolist(), contributions=row[::-1].tolist(),
                impact=(p / r[-1]).tolist(), intensity=intensity.tolist())


def contributions_at(model, revision, wavelengths):
    """Interpolate native, integrated shell fluxes onto a shared vacuum grid."""
    info = _matching(model, wavelengths[0], revision)
    if wavelengths[-1] > info['maximum'] or not np.all(np.diff(wavelengths) > 0):
        raise ValueError("Invalid formation wavelength grid")
    radius, shells = _records(info['folder'], "dFR_DATA")
    rows, bounds = [], []
    for wave in wavelengths:
        j = min(max(1, bisect_left(shells, wave, key=_wave)), len(shells)-1)
        left, right = shells[j-1], shells[j]
        t = (wave-_wave(left)) / (_wave(right)-_wave(left))
        row = (1-t)*left[:-1].astype(float) + t*right[:-1].astype(float)
        if not np.isfinite(row).all() or row.sum() <= 0:
            raise ValueError("Invalid shell contributions")
        rows.append(row[::-1])
        bounds.append(_radii(radius, row))
    if available(model) != info:
        raise ValueError("Diagnostics changed during comparison")
    return radius[::-1].astype(float), np.asarray(rows), bounds
