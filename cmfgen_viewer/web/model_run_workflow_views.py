"""Routes for the externally executed main CMFGEN model workflow."""

from __future__ import annotations

from flask import abort, render_template, jsonify

from .browser import make_breadcrumb
from ..runner.main_workflow import ModelRunWorkflowError, inspect_main_model_workflow
from .view_common import viewer_config, bp
from ..runner.main_workflow import resolve_workflow_model
from ..model.correction_history import correction_history


def _breadcrumb(source_path: str) -> list[dict[str, str | None]]:
    breadcrumb = make_breadcrumb(source_path)
    if breadcrumb:
        breadcrumb[-1]["path"] = source_path
    breadcrumb.append({"name": "Main model computation", "path": None})
    return breadcrumb


@bp.route("/model-actions/main-computation/<path:source_path>")
def model_main_computation(source_path: str):
    config = viewer_config()
    if not bool(config.get("read_write_enabled", False)):
        abort(403)
    try:
        state = inspect_main_model_workflow(
            str(config.get("basepath", ".")),
            model_relpath=source_path,
            config=config,
        )
    except ModelRunWorkflowError:
        abort(404)
    return render_template(
        "model_main_computation.html",
        source_path=source_path,
        state=state,
        breadcrumb=_breadcrumb(source_path),
    )


@bp.route('/model-actions/correction-history/<path:source_path>')
def model_correction_history(source_path):
    config = viewer_config()
    if not config.get('read_write_enabled', False):
        abort(403)
    try:
        _, model = resolve_workflow_model(str(config.get('basepath', '.')), source_path)
    except ModelRunWorkflowError:
        abort(404)
    response = jsonify(correction_history(model))
    response.headers['Cache-Control'] = 'no-store'
    return response
