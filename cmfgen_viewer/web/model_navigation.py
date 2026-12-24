"""Shared model navigation context for folder, file, and workflow pages."""

from pathlib import Path

from ..core.paths import resolve_path
from ..model.detection import is_model_directory
from ..model.staging import is_sn_model_directory
from ..spectra.io import discover_final_spectrum_files


MODEL_PAGES = {
    "viewer.atmosphere",
    "viewer.model_runner_launch", "viewer.view", "viewer.spectrum", "viewer.model_parameters",
    "viewer.model_structure_update",
    "viewer.model_lte_hydro", "viewer.model_main_computation",
    "viewer.model_workflow_plan", "viewer.model_create_from_solution",
    "viewer.model_rename", "viewer.model_cleanup", "viewer.model_out2in", "viewer.model_history",
}


def model_navigation_context(config, endpoint, view_args):
    if endpoint not in MODEL_PAGES:
        return None
    requested = view_args.get("source_path", view_args.get("path", ""))
    base = Path(str(config.get("basepath", "."))).resolve()
    try:
        target = resolve_path(str(base), requested)
    except (FileNotFoundError, NotADirectoryError):
        return None
    candidate = target if target.is_dir() else target.parent
    model = None
    # Prefer the outer model over its LTE workspace, which can have its own
    # MODEL_SPEC/VADAT. Navigation always returns to the same parent model.
    while candidate.is_relative_to(base):
        if is_model_directory(candidate):
            model = candidate
        if candidate == base:
            break
        candidate = candidate.parent
    if model is None:
        return None
    active = {
        "viewer.atmosphere": "atmosphere",
        "viewer.model_runner_launch": "runner",
        "viewer.spectrum": "spectrum", "viewer.model_parameters": "parameters",
        "viewer.model_structure_update": "parameters",
        "viewer.model_lte_hydro": "lte", "viewer.model_main_computation": "main",
        "viewer.model_create_from_solution": "create", "viewer.model_rename": "rename",
        "viewer.model_cleanup": "cleanup", "viewer.model_out2in": "out2in", "viewer.model_history": "history",
    }.get(endpoint, "")
    if endpoint == "viewer.view" and target == model:
        active = "folder"
    elif endpoint == "viewer.model_workflow_plan":
        active = "lte" if view_args.get("scope") == "lte-hydro" else "main"
    browsing = endpoint == "viewer.view"
    copying_file = browsing and target.is_file()
    return {
        "path": model.relative_to(base).as_posix(),
        "absolute_path": str(model),
        "copy_path": str(target if browsing else model),
        "copy_path_kind": "file" if copying_file else "folder" if browsing else "model",
        "read_write": bool(config.get("read_write_enabled", False)),
        "supports_staging": not is_sn_model_directory(model),
        "has_atmosphere": (model / "RVTJ").is_file(),
        "has_spectrum": discover_final_spectrum_files(model) is not None,
        "active": active,
        "grouped_shortcuts": endpoint == "viewer.spectrum" or (
            endpoint == "viewer.view" and (
                target == model or (target.is_file() and target.parent == model)
            )
        ),
    }
