"""Read-only comparison of two independently sampled atmospheres."""
from pathlib import Path
import math
import sqlite3

from flask import abort, jsonify, render_template, request, url_for

from ..core.paths import resolve_path
from ..formats.tokens import parse_float_token
from ..model.detection import is_model_directory
from ..model.metadata import read_model
from ..parsers.atmosphere import atmosphere_profiles
from ..spectra.atmosphere_comparison import compare_spectra, products
from ..spectra.options import spectrum_lambda_bounds
from ..spectra.summary_cache import list_model_summaries
from .view_common import bp, viewer_config


def _model(base, name):
    model = resolve_path(str(base), name)
    if not is_model_directory(model) or not (model/'RVTJ').is_file():
        raise FileNotFoundError(name)
    return model


def _choices(base, names):
    # Avoid walking large model trees. Also accept any typed relative path.
    choices = set(names)
    cache = viewer_config().get('summary_cache_db')
    if cache and Path(cache).is_file():
        try:
            choices.update(row['path'] for row in list_model_summaries(str(cache), basepath=str(base)))
        except sqlite3.Error:
            pass
    parents = {base}
    for name in names:
        try:
            model = resolve_path(str(base), name)
            if model != base:
                parents.add(model.parent)
        except OSError:
            continue
    for parent in parents:
        try:
            choices.update(p.relative_to(base).as_posix() for p in parent.iterdir()
                           if (p/'RVTJ').is_file() and (p/'MODEL_SPEC').is_file())
        except OSError:
            continue
    return sorted(choices, key=str.casefold)


def _number(value):
    number = parse_float_token(str(value))
    return number if number is not None and math.isfinite(number) else None


def _parameters(metadata):
    params, controls = metadata['params'], metadata['vadat']
    values = {f'MOD_SUM · {key}': str(v) for key, v in params.items()}
    for key in ('ND', 'NC', 'NP', 'NT', 'NCF'):
        if key in metadata:
            values[f'MOD_SUM · {key}'] = str(metadata[key])
    for name, species in metadata['species'].items():
        if 'mass_frac' in species:
            values[f'Mass fraction · {name}'] = str(species['mass_frac'])
    values.update({f'VADAT · {key}': str(v) for key, v in controls.items()})
    return values


def _differences(pair):
    a, b = map(_parameters, pair)
    rows = []
    for key in dict.fromkeys([*a, *b]):
        x, y = a.get(key), b.get(key)
        left, right = _number(x), _number(y)
        delta = '—'
        changed = x != y
        if left is not None and right is not None:
            changed = left != right
            delta = f'{right-left:+.5g}' if changed else '0'
        rows.append(dict(key=key, a=x, b=y, delta=delta, changed=changed))
    return sorted(rows, key=lambda row: not row['changed'])


@bp.get('/atmospheres/compare')
def compare_atmospheres():
    base = Path(viewer_config()['basepath']).resolve()
    names = [name or '.' for name in request.args.getlist('model')]
    profiles, metadata = [], []
    error = None
    if len(names) >= 2:
        try:
            for name in names:
                model = _model(base, name)
                profile = atmosphere_profiles(model)
                if not profile:
                    raise ValueError
                profile['path'] = name
                if len(profiles) < 2:
                    final, revision = products(model)
                    profile.update(final=final, revision=revision, continuum=(model/'obs/obs_cont').is_file())
                    if revision:
                        profile['sample_url'] = url_for('viewer.flux_sample', path='' if name == '.' else name)
                    metadata.append(read_model(model))
                profiles.append(profile)
        except (OSError, ValueError):
            error = f'Cannot read a complete RVTJ atmosphere for {name}. Check the model path and output.'
            profiles = []
    return render_template('compare_atmospheres.html', names=names, choices=_choices(base, names),
                           profiles=profiles, error=error,
                           rows=_differences(metadata) if profiles else [])


@bp.get('/atmospheres/spectra')
def atmosphere_spectra():
    config = viewer_config()
    names = request.args.getlist('model')
    speed = request.args.get('speed', type=float)
    centre = request.args.get('centre', type=float)
    coordinate = request.args.get('radius', 'inner')
    if (len(names) != 2 or speed is None or not 0 <= speed <= 30000 or
            centre is None or not 0 < centre < math.inf or coordinate not in ('inner', 'solar', 'photo')):
        abort(400)
    try:
        models = [_model(config['basepath'], name) for name in names]
        revisions = request.args.getlist('revision')
        divisors = []
        for model in models:
            # Only the dimensionless radius conversion needs the atmosphere.
            if coordinate == 'solar' or not speed or len(revisions) != 2 or not all(revisions):
                divisors.append(6.957)
                continue
            p = atmosphere_profiles(model)
            if not p:
                raise ValueError('Missing radial grid')
            divisor = p['fields']['radius'][0] if coordinate == 'inner' else p['markers'].get('photosphere')
            if not divisor:
                raise ValueError('No common photospheric coordinate')
            divisors.append(divisor)
        data = compare_spectra(models, spectrum_lambda_bounds(config), centre, speed,
                               request.args.get('mode') != 'jy', divisors, revisions)
    except OSError:
        return jsonify(error='Model or spectrum unavailable. Check the files or select flux in Jy.'), 404
    except ValueError as exc:
        return jsonify(error=str(exc)), 422
    response = jsonify(data)
    response.cache_control.no_store = True
    return response
