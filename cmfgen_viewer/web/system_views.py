"""Runtime information and guarded application-maintenance routes."""

from __future__ import annotations

import platform
import time
from functools import wraps
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Thread

from flask import (
    abort,
    current_app,
    jsonify,
    redirect,
    render_template,
    request,
    url_for,
)

from ..spectra.cache_jobs import CACHE_MAINTENANCE_ACTIONS, cache_maintenance_job_create, run_cache_maintenance_job
from ..spectra.grid_catalog import imported_grid_inventory
from ..spectra.observed_spectrum import list_upload_manifests
from ..spectra.options import spectrum_lambda_bounds
from ..spectra.summary_jobs import SUMMARY_JOB_DETAILS, SUMMARY_JOB_KIND
from ..spectra.summary_cache import (
    delete_model_summary_namespace,
    delete_model_summary_namespaces_except,
    list_model_summary_namespaces,
)
from .view_common import notification_url, cache_jobs, grid_jobs, viewer_config, bp
from ..spectra.upload_loading import upload_root_path


def _package_version(name: str) -> str:
    try:
        return version(name)
    except PackageNotFoundError:
        return ""


def _format_size(total_bytes: int) -> str:
    value = float(max(0, total_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.2f} {unit}"
        value /= 1024.0
    return f"{total_bytes} B"


def _cache_namespaces(summary_cache_db: str, *, current_basepath: str) -> list[dict[str, object]]:
    namespaces = list_model_summary_namespaces(summary_cache_db)
    for item in namespaces:
        basepath = str(item.get("basepath", ""))
        item["is_current"] = basepath == current_basepath
        item["exists"] = bool(basepath) and Path(basepath).expanduser().is_dir()
    namespaces.sort(key=lambda item: (not bool(item.get("is_current")), str(item.get("basepath", "")).lower()))
    return namespaces


def _maintenance_job_payload(snapshot: dict[str, object] | None) -> dict[str, object] | None:
    if not isinstance(snapshot, dict):
        return None
    processed = int(snapshot.get("processed", 0) or 0)
    total = int(snapshot.get("total", 0) or 0)
    status = str(snapshot.get("status", ""))
    progress = 100.0 if status == "completed" else (100.0 * processed / total if total > 0 else 0.0)
    return {
        **snapshot,
        "processed": processed,
        "total": total,
        "progress_percent": min(100.0, max(0.0, progress)),
    }


@bp.route("/system/")
def system_status():
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))
    upload_root = upload_root_path(config)
    requested_job_id = str(request.args.get("job", "")).strip()
    maintenance_job = cache_jobs().snapshot(requested_job_id) if requested_job_id else None
    if maintenance_job and maintenance_job.get("kind") == SUMMARY_JOB_KIND:
        return redirect(url_for("viewer.bulk_summary_job", job_id=requested_job_id))
    namespaces = _cache_namespaces(summary_cache_db, current_basepath=basepath)
    current_namespace = next(
        (item for item in namespaces if item.get("is_current")), None
    )

    if maintenance_job is None:
        maintenance_job = cache_jobs().latest(basepath=basepath, kind="cache-maintenance")
    maintenance_job_payload = _maintenance_job_payload(maintenance_job)

    uploads = list_upload_manifests(upload_root)
    upload_bytes = sum(int(item.get("size", 0) or 0) for item in uploads)
    lambda_min, lambda_max = spectrum_lambda_bounds(config)
    cache_path = Path(summary_cache_db).expanduser()
    cache_size = cache_path.stat().st_size if cache_path.is_file() else 0
    active_grid_jobs = len(grid_jobs().snapshots(status="running"))
    cache_tasks = cache_jobs().snapshots(status="running", exclude=SUMMARY_JOB_DETAILS)
    active_summary_jobs = sum(item.get("kind") == SUMMARY_JOB_KIND for item in cache_tasks)
    active_cache_jobs = len(cache_tasks) - active_summary_jobs
    fit_pool_size = int(config.get("fit_pool_size_max", 0) or 0)
    read_write_enabled = bool(config.get("read_write_enabled", False))
    cmfgen_sources = config.get("cmfgen_config_sources", {})
    if not isinstance(cmfgen_sources, dict):
        cmfgen_sources = {}
    runtime_rows = [
        ["Model base directory", basepath],
        ["Model directory access", "Read-write" if read_write_enabled else "Read-only"],
        ["Model directory access source", str(cmfgen_sources.get("read_write") or "default")],
        ["Recovery", "Keep fresh inputs and diagnostic excerpts; omit calculated state"],
        ["CMFGEN root", str(config.get("cmfgen_root") or "Not configured")],
        ["CMFGEN root source", str(cmfgen_sources.get("cmfgen_root") or "None")],
        ["Atomic-data root", str(config.get("atomic_root") or "Not configured")],
        ["Atomic-data root source", str(cmfgen_sources.get("atomic_root") or "None")],
        ["Runner thread default", str(config.get("cmfgen_runner_threads") or "Inherited")],
        ["Runner thread source", str(cmfgen_sources.get("threads") or "default")],
        ["Summary cache database", summary_cache_db],
        ["Summary cache size", _format_size(cache_size)],
        ["Upload storage", str(upload_root)],
        ["Managed uploads", f"{len(uploads)} ({_format_size(upload_bytes)})"],
        ["Spectrum wavelength range", f"{lambda_min:g} .. {lambda_max:g} Å"],
        ["Fit worker limit", str(fit_pool_size) if fit_pool_size > 0 else "Automatic"],
        ["Show hidden files", "Yes" if bool(config.get("show_all", False)) else "No"],
        [
            "HTTP authentication",
            "Enabled" if bool(config.get("auth_enabled", False)) else "Disabled",
        ],
        ["Debug mode", "Enabled" if current_app.debug else "Disabled"],
        ["Python", platform.python_version()],
        ["Flask", _package_version("flask")],
    ]

    return render_template(
        "system.html",
        imported_grids=imported_grid_inventory(config),
        runtime_rows=runtime_rows,
        namespaces=namespaces,
        current_basepath=basepath,
        current_entry_count=int(current_namespace.get("entry_count", 0) or 0)
        if current_namespace
        else 0,
        summary_cache_db=summary_cache_db,
        maintenance_job=maintenance_job_payload,
        upload_root=upload_root,
        upload_count=len(uploads),
        upload_size=_format_size(upload_bytes),
        active_grid_jobs=active_grid_jobs,
        active_cache_jobs=active_cache_jobs,
        active_summary_jobs=active_summary_jobs,
        active_task_count=active_grid_jobs + active_cache_jobs + active_summary_jobs,
        read_write_enabled=read_write_enabled,
    )


@bp.route("/system/cache/maintain", methods=["POST"])
def system_cache_maintain():
    action = str(request.form.get("action", "")).strip()
    if action not in CACHE_MAINTENANCE_ACTIONS:
        abort(400)
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))
    job_id, existing = cache_maintenance_job_create(
        cache_jobs(), action=action, basepath=basepath
    )
    startup_error = ""
    if not existing:
        try:
            worker = Thread(
                target=run_cache_maintenance_job,
                kwargs={
                    "store": cache_jobs(), "job_id": job_id,
                    "summary_cache_db": summary_cache_db, "basepath": basepath,
                },
                daemon=True,
            )
            worker.start()
        except Exception as exc:
            startup_error = f"Could not start cache maintenance worker: {exc}"
            cache_jobs().update(job_id, status="failed", phase="Failed",
                error=startup_error, finished_at=time.time())
    if existing:
        snapshot = cache_jobs().snapshot(job_id, exclude=SUMMARY_JOB_DETAILS)
        if snapshot is not None and snapshot.get("kind") == SUMMARY_JOB_KIND:
            return redirect(notification_url("viewer.bulk_summary_job", job_id=job_id,
                notice="Wait for bulk summarization to finish before starting cache maintenance."), code=303)
        return redirect(
            notification_url(
                "viewer.system_status",
                job=job_id,
                error="Another cache maintenance job is already running; the requested action was not started.",
                _anchor="model-cache",
            )
        )
    return redirect(
        notification_url(
            "viewer.system_status",
            job=job_id,
            _anchor="model-cache",
            **({"error": startup_error} if startup_error else {"message": "Cache maintenance started."}),
        )
    )


@bp.route("/system/cache/job/<job_id>")
def system_cache_job_status(job_id: str):
    snapshot = cache_jobs().snapshot(job_id)
    if snapshot is None or snapshot.get("kind") == SUMMARY_JOB_KIND:
        return jsonify(
            {"ok": False, "error": "Cache maintenance job is not available."}
        ), 404
    response = jsonify({"ok": True, "job": _maintenance_job_payload(snapshot)})
    response.headers["Cache-Control"] = "no-store"
    return response


def _known_cache_namespaces(summary_cache_db: str) -> set[str]:
    return {str(item.get("basepath", "")) for item in list_model_summary_namespaces(summary_cache_db)}


def _reject_cleanup_while_maintenance_runs():
    if not cache_jobs().snapshots(status="running", exclude=SUMMARY_JOB_DETAILS):
        return None
    return redirect(
        notification_url(
            "viewer.system_status",
            error="Wait for cache maintenance or bulk summarization to finish before deleting cache entries.",
            _anchor="model-cache",
        )
    )


def _guard_cache_cleanup(view):
    @wraps(view)
    def guarded():
        # Hold the job-store lock through deletion so job creation cannot race
        # the check. Long background model reads do not hold this lock.
        with cache_jobs().exclusive():
            blocked = _reject_cleanup_while_maintenance_runs()
            return blocked if blocked is not None else view()
    return guarded


@bp.route("/system/cache/delete-base", methods=["POST"])
@_guard_cache_cleanup
def system_cache_delete_base():
    config = viewer_config()
    current_basepath = str(config.get("basepath", "."))
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))
    target = str(request.form.get("basepath", ""))
    if not target or target not in _known_cache_namespaces(summary_cache_db):
        abort(404)
    deleted = delete_model_summary_namespace(summary_cache_db, basepath=target)
    label = "current base" if target == current_basepath else target
    return redirect(
        notification_url("viewer.system_status", message=f"Removed {deleted} cached model(s) for {label}.", _anchor="model-cache")
    )


@bp.route("/system/cache/delete-unavailable", methods=["POST"])
@_guard_cache_cleanup
def system_cache_delete_unavailable():
    config = viewer_config()
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))
    unavailable = [
        str(item.get("basepath", ""))
        for item in list_model_summary_namespaces(summary_cache_db)
        if not Path(str(item.get("basepath", ""))).expanduser().is_dir()
    ]
    deleted = sum(delete_model_summary_namespace(summary_cache_db, basepath=item) for item in unavailable)
    return redirect(
        notification_url(
            "viewer.system_status",
            message=f"Removed {deleted} cached model(s) from {len(unavailable)} unavailable base(s).",
            _anchor="model-cache",
        )
    )


@bp.route("/system/cache/delete-noncurrent", methods=["POST"])
@_guard_cache_cleanup
def system_cache_delete_noncurrent():
    config = viewer_config()
    current_basepath = str(config.get("basepath", "."))
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))
    deleted = delete_model_summary_namespaces_except(summary_cache_db, basepath=current_basepath)
    return redirect(
        notification_url(
            "viewer.system_status",
            message=f"Removed {deleted} cached model(s) outside the current base.",
            _anchor="model-cache",
        )
    )
