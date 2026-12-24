"""Read-only atmosphere portrait."""
from flask import abort, jsonify, render_template, request

from ..core.paths import resolve_path
from ..model.detection import is_model_directory
from ..parsers.atmosphere import atmosphere_profiles
from ..spectra import flux_diagnostics
from .browser import make_breadcrumb
from .view_common import bp, viewer_config


@bp.get('/atmosphere/', defaults={'path': ''})
@bp.get('/atmosphere/<path:path>')
def atmosphere(path):
    try:
        model = resolve_path(str(viewer_config()['basepath']), path)
        if not is_model_directory(model) or not (model / 'RVTJ').is_file():
            abort(404)
        profiles = atmosphere_profiles(model)
    except OSError:
        abort(404)
    return render_template('atmosphere.html', model=model.name, profiles=profiles, path=path,
                           diagnostics=flux_diagnostics.available(model),
                           breadcrumb=make_breadcrumb(path) + [{'name': 'Atmosphere', 'path': None}])


@bp.get('/flux-diagnostics/', defaults={'path': ''})
@bp.get('/flux-diagnostics/<path:path>')
def flux_sample(path):
    wavelength = request.args.get('wavelength', type=float)
    if wavelength is None or not 0 < wavelength < float('inf'):
        abort(400)
    try:
        model = resolve_path(str(viewer_config()['basepath']), path)
        if not is_model_directory(model):
            abort(404)
        revision = request.args.get('revision')
        if 'speed' in request.args:
            speed = request.args.get('speed', type=float)
            if speed is None or not 0 < speed <= 30000:
                abort(400)
            result = flux_diagnostics.spectral_window(model, wavelength, speed, revision=revision)
        else:
            result = flux_diagnostics.sample(model, wavelength, revision=revision)
    except (OSError, ValueError):
        abort(404)
    response = jsonify(result)
    response.cache_control.no_store = True
    return response
