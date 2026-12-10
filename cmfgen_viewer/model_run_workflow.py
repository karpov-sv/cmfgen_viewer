"""Readiness and result inspection for main CMFGEN model workflows."""

from __future__ import annotations

from .native_version import output_revision
from pathlib import Path

from .core.paths import resolve_path
from .model_detection import is_model_directory
from .model_convergence import inspect_model_convergence
from .model_editor import model_inputs_modified_since_solution
from .model_preflight import inspect_model_preflight
from .model_activity import inspect_model_activity
from .model_runtime import inspect_workflow_runtime
from .process_monitor import snapshot_native_processes
from .workflow_preflight import inspect_stage_preflight
from .workflow_plan import external_stage_command


class ModelRunWorkflowError(ValueError):
    """Raised when a main-model workflow target is invalid."""


MAIN_REQUIRED_FILES = ("VADAT", "MODEL_SPEC", "IN_ITS")
MAIN_RESULT_FILES = ("MOD_SUM", "OUTGEN", "batch.log", "MODEL", "RVTJ")


def _available_file(path: Path) -> bool:
    return path.is_file()


def resolve_workflow_model(basepath: str, model_relpath: str) -> tuple[str, Path]:
    text = str(model_relpath).strip()
    rel = Path(text)
    if not text or text in {".", "/"} or rel.is_absolute() or ".." in rel.parts:
        raise ModelRunWorkflowError("Model path must remain under the configured root.")
    normalized = Path(*(part for part in rel.parts if part not in {"", "."})).as_posix()
    try:
        model_dir = resolve_path(basepath, normalized)
    except FileNotFoundError as exc:
        raise ModelRunWorkflowError("Model directory was not found.") from exc
    if not is_model_directory(model_dir):
        raise ModelRunWorkflowError("Path is not a recognized CMFGEN model directory.")
    return normalized, model_dir


def _file_record(path: Path) -> dict[str, object]:
    exists = _available_file(path)
    modified_ns = 0
    size = 0
    if exists:
        try:
            info = path.stat()
            modified_ns = info.st_mtime_ns
            size = info.st_size
        except OSError:
            exists = False
    return {
        "name": path.name,
        "path": str(path),
        "exists": exists,
        "modified_ns": modified_ns,
        "size": size,
    }


def inspect_main_model_workflow(basepath: str, *, model_relpath: str, config: dict | None = None) -> dict[str, object]:
    normalized, model_dir = resolve_workflow_model(basepath, model_relpath)
    prerequisites = [_file_record(model_dir / name) for name in MAIN_REQUIRED_FILES]
    gamma_candidates = (model_dir / "GAMMAS_IN", model_dir / "GAMMAS")
    gamma_input = next((path for path in gamma_candidates if _available_file(path)), None)
    gamma_ready = gamma_input is not None
    prerequisites.append(
        {
            "name": "GAMMAS_IN or GAMMAS",
            "filename": gamma_input.name if gamma_input is not None else "",
            "path": " / ".join(str(path) for path in gamma_candidates),
            "exists": gamma_ready,
            "modified_ns": gamma_input.stat().st_mtime_ns if gamma_input is not None else 0,
            "size": 0,
        }
    )
    lte_handoff_required = (model_dir / "lte").is_dir()
    if lte_handoff_required:
        prerequisites.extend(
            _file_record(model_dir / name) for name in ("RVSIG_COL", "ROSSELAND_LTE_TAB")
        )
    missing = [str(item["name"]) for item in prerequisites if not item["exists"]]
    files_ready = not missing
    preflight = inspect_model_preflight(model_dir)
    # One process walk serves the activity check and runtime panel of this status view.
    processes = snapshot_native_processes()
    stage_preflight = inspect_stage_preflight(
        model_dir, "main", config=config, activity=inspect_model_activity(model_dir, snapshot=processes))
    script_errors = {issue.get("file") for issue in preflight["issues"]
                     if issue["code"] == "script-not-executable"}
    preflight["issues"].extend(
        issue for issue in stage_preflight["issues"]
        if not (issue["code"] == "stage-script-not-executable" and issue.get("file") in script_errors)
    )
    preflight["counts"] = {level: sum(i["severity"] == level for i in preflight["issues"])
                           for level in ("error", "warning", "info")}
    preflight["blocking"] = bool(preflight["counts"]["error"])
    preflight["passed"] = not preflight["blocking"]
    ready = bool(files_ready and not preflight["blocking"])

    dependency_paths = [model_dir / name for name in MAIN_REQUIRED_FILES]
    if gamma_input is not None:
        dependency_paths.append(gamma_input)
    try:
        dependency_paths.extend(
            path
            for path in model_dir.iterdir()
            if path.name.endswith("_IN") and _available_file(path)
        )
    except OSError:
        pass
    dependency_paths.extend(
        path
        for path in (model_dir / "RVSIG_COL", model_dir / "ROSSELAND_LTE_TAB")
        if _available_file(path)
    )
    try:
        dependency_mtime = max(
            (path.stat().st_mtime_ns for path in dependency_paths if _available_file(path)),
            default=0,
        )
    except OSError:
        dependency_mtime = 0

    results = [_file_record(model_dir / name) for name in MAIN_RESULT_FILES]
    result_by_name = {str(item["name"]): item for item in results}
    mod_sum = result_by_name["MOD_SUM"]
    marker_stale = model_inputs_modified_since_solution(model_dir)
    mod_sum_fresh = bool(
        files_ready
        and mod_sum["exists"]
        and int(mod_sum["modified_ns"]) >= dependency_mtime
        and not marker_stale
    )
    if not mod_sum["exists"]:
        result_status = "missing"
    elif mod_sum_fresh:
        result_status = "current"
    else:
        result_status = "stale"
    runtime = inspect_workflow_runtime(model_dir, "main", snapshot=processes)
    from .retrospective_diagnostics import inspect_main_recommendations
    recommendations = inspect_main_recommendations(
        model_dir, active=runtime["active"] or stage_preflight["activity"]["state"] != "idle")
    return {
        "main_diagnostics": recommendations,
        "model_relpath": normalized,
        "model_path": str(model_dir),
        "prerequisites": prerequisites,
        "missing": missing,
        "files_ready": files_ready,
        "preflight": preflight,
        "activity": stage_preflight["activity"],
        "ready": ready,
        "command": external_stage_command(model_dir, "main"),
        "results": results,
        "mod_sum_fresh": mod_sum_fresh,
        "result_status": result_status,
        "solution_patch_revision": output_revision(model_dir/"MOD_SUM"),
        "marker_stale": marker_stale,
        "lte_handoff_required": lte_handoff_required,
        "convergence": inspect_model_convergence(model_dir),
        "runtime": runtime,
    }
