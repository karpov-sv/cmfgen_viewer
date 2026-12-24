"""Read-only atmosphere portrait."""
from flask import abort, render_template

from ..core.paths import resolve_path
from ..model.detection import is_model_directory
from ..parsers.atmosphere import atmosphere_profiles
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
    return render_template('atmosphere.html', model=model.name, profiles=profiles,
                           breadcrumb=make_breadcrumb(path) + [{'name': 'Atmosphere', 'path': None}])
