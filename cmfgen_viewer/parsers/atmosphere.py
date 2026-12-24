"""Assemble outward-ordered profiles, retaining native RVTJ depth numbers."""
import numpy as np

from ..formats.tokens import parse_float_token
from ..model.metadata import read_model
from .ionization import ionization_profiles
from .rvtj import read_rvtj_vectors


def _rosseland(path, radius):
    rows = []
    try:
        with path.open(encoding='utf-8', errors='replace') as stream:
            for line in stream:
                fields = line.lower().split()
                if fields[:3] == ['r', 'i', 'tau(ross)']:
                    break
            for line in stream:
                fields = line.split()
                if not fields or fields[0].startswith('NB:'):
                    break
                if len(fields) < 3 or fields[1] != str(len(rows) + 1):
                    return None
                rows.append((parse_float_token(fields[0]), parse_float_token(fields[2])))
    except OSError:
        return None
    if len(rows) < 2:
        return None
    r, tau = np.asarray(rows[::-1], dtype=float).T
    if (not np.isfinite([r, tau]).all() or np.any(np.diff(r) <= 0)
            or np.any(np.diff(tau) > 0) or np.any(tau <= 0)
            or not np.allclose(r[[0, -1]], radius[[0, -1]], rtol=0.005, atol=0)):
        return None
    # Clamp small endpoint shifts between iterations. Interpolate in log tau.
    return np.exp(np.interp(radius, r, np.log(tau)))


def _crossing(radius, difference):
    for i, (a, b) in enumerate(zip(difference, difference[1:])):
        if a <= 0 <= b and a < b:
            return float(radius[i] + (radius[i+1] - radius[i]) * (-a / (b - a)))
    return None


def _portrait_parameters(model, metadata, markers):
    """Prefer the converged output to controls edited for a future run."""
    summary = read_model(model)
    params, controls = summary['params'], summary['vadat']

    def first(*candidates):
        for raw, source in candidates:
            number = parse_float_token(str(raw))
            if number is not None and np.isfinite(number) and number >= 0:
                return number, source
        return None, None

    mdot, mdot_source = first((metadata.get('Mdot(Msun/yr)'), 'RVTJ'),
                              (params.get('Mdot'), 'MOD_SUM'), (controls.get('MDOT'), 'VADAT'))
    vinf, vinf_source = first((params.get('Vinf1'), 'MOD_SUM'), (controls.get('VINF'), 'VADAT'))
    luminosity, luminosity_source = first((metadata.get('L(Lsun)'), 'RVTJ'), (params.get('L*'), 'MOD_SUM'))
    # MOD_SUM may end at an optical depth other than the photosphere.
    tau = parse_float_token(str(params.get('Tau')))
    photospheric = tau is not None and abs(tau - 2/3) < .001
    teff = parse_float_token(str(params.get('Teff(K)'))) if photospheric else None
    teff_source = 'MOD_SUM'
    rphot = markers.get('photosphere')
    rphot_source = 'MEANOPAC' if rphot else None
    if rphot:
        rphot /= 6.957  # RVTJ radii in 10^10 cm
    elif photospheric:
        rphot, rphot_source = first((params.get('R_/Rsun'), 'MOD_SUM'))
    if not teff or not np.isfinite(teff) or teff <= 0:
        teff_source = 'L and Rphot' if luminosity and rphot else None
        teff = 5772 * (luminosity / rphot**2)**.25 if luminosity and rphot else None
    return dict(mdot=mdot, mdot_source=mdot_source, vinf=vinf, vinf_source=vinf_source,
                teff=teff, luminosity=luminosity, rphot=rphot, teff_source=teff_source,
                luminosity_source=luminosity_source, rphot_source=rphot_source)


def atmosphere_profiles(model):
    metadata, vectors, _ = read_rvtj_vectors(model / 'RVTJ')
    radius = np.asarray(vectors.get('radius', {}).get('values', []))
    n = len(radius)
    if (n < 2 or metadata.get('ND', n) != n or not np.isfinite(radius).all()
            or np.any(radius <= 0)):
        return None
    order = slice(None, None, -1 if radius[0] > radius[-1] else 1)
    radius = radius[order]
    if np.any(np.diff(radius) <= 0):
        return None
    data = {'radius': radius, 'depth': np.arange(1, n+1)[order]}
    for key in ('temperature', 'velocity', 'mass_density', 'electron_density',
                'clumping_factor', 'atom_density'):
        values = np.asarray(vectors.get(key, {}).get('values', []))[order]
        if len(values) == n and np.isfinite(values).all() and (key == 'velocity' or np.all(values > 0)):
            data[key] = values
    if 'temperature' not in data:
        return None
    data['temperature'] = data['temperature'] * 1e4
    tau = _rosseland(model / 'MEANOPAC', radius)
    markers = {}
    if tau is not None:
        data['tau'] = tau
        markers['photosphere'] = _crossing(radius, np.log(2/3) - np.log(tau))
    if {'velocity', 'mass_density', 'atom_density', 'electron_density'} <= data.keys():
        # Isothermal ideal-gas sound speed, cgs to km/s.
        particles = data['electron_density'] + data['atom_density']
        speed = np.sqrt(1.380649e-16 * data['temperature'] * particles / data['mass_density']) / 1e5
        markers['sonic'] = _crossing(radius, data['velocity'] - speed)
    data.pop('atom_density', None)
    ions = ionization_profiles(model, data['depth'], metadata.get('Completion of Model'), vectors)
    return {**_portrait_parameters(model, metadata, markers), 'ions': ions, 'fields': {k: v.tolist() for k, v in data.items()}, 'markers': markers}
