"""Model summary and multi-model spectrum routes."""

from __future__ import annotations

from pathlib import Path
from threading import Thread
import time

from flask import abort, jsonify, redirect, render_template, request, url_for

from .browser import make_breadcrumb
from ..core.paths import resolve_path
from ..model.detection import is_model_context_path
from ..spectra.hr_diagram import load_mamajek_hr_overlay
from ..model.summary import SUMMARY_COLUMNS, summary_table_row
from ..spectra.observed_spectrum import list_upload_manifests, parse_uploaded_spectrum
from ..spectra.io import discover_final_spectrum_files, load_obs_spectrum
from ..spectra.options import normalize_spectrum_mode, spectrum_lambda_bounds
from ..spectra.plots import build_both_plot, build_normalized_plot, build_observed_overlay_trace
from ..spectra.summary_cache import list_model_summaries
from ..spectra.summary_jobs import (
    SUMMARY_JOB_DETAILS,
    SUMMARY_JOB_KIND,
    run_summary_job,
    summary_job_create,
    summary_job_progress,
    summary_job_retry_paths,
)
from ..spectra.upload_service import create_upload_bundle
from .upload_views import upload_entry_for_display
from .view_common import (
    bulk_spectra_redirect,
    bulk_spectra_url,
    cache_jobs,
    notification_url,
    collect_obs_tokens,
    collect_quick_links,
    collect_rel_paths,
    resolve_selected_model_dirs,
    spectrum_link_context,
    upload_root_path,
    viewer_config,
    bp,
)


@bp.route("/bulk/summarize/", defaults={"path": ""}, methods=["POST"])
@bp.route("/bulk/summarize/<path:path>", methods=["POST"])
def bulk_summarize(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    try:
        directory = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not directory.is_dir():
        abort(404)

    if is_model_context_path(str(directory)):
        abort(400)

    selected_paths = collect_rel_paths(request.form.getlist("selected_models"))
    if not selected_paths:
        return redirect(url_for("viewer.view", path=path))

    return _start_summary_job(path, selected_paths, force_refresh=request.form.get("force_refresh") == "1")


def _start_summary_job(path: str, selected_paths: list[str], *, force_refresh: bool, parent_job_id: str = ""):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    store = cache_jobs()
    job_id, existing = summary_job_create(
        store, basepath=basepath, path=path, selected_paths=selected_paths,
        force_refresh=force_refresh, parent_job_id=parent_job_id,
    )
    notice = ""
    if existing:
        active = store.snapshot(job_id)
        if active is None:
            return redirect(url_for("viewer.bulk_summary_job", job_id=job_id), code=303)
        if active.get("kind") != SUMMARY_JOB_KIND:
            return redirect(notification_url("viewer.system_status", job=job_id,
                error="Wait for cache maintenance to finish before summarizing models.", _anchor="model-cache"), code=303)
        if (active["path"] != path or active["basepath"] != basepath
            or set(active["selected_paths"]) != set(selected_paths) or active["force_refresh"] != force_refresh):
            notice = "Another bulk summary is running; this selection was not started."
    else:
        try:
            worker = Thread(target=run_summary_job, kwargs={
                "store": store, "job_id": job_id,
                "summary_cache_db": str(config.get("summary_cache_db", "model_summary_cache.sqlite")),
            }, daemon=True)
            worker.start()
        except Exception as exc:
            store.update(job_id, status="failed", phase="Failed", finished_at=time.time(),
                         error=f"Could not start summary worker: {exc}")
    return redirect(notification_url("viewer.bulk_summary_job", job_id=job_id, notice=notice), code=303)


def _summary_job_snapshot(job_id: str, *, compact: bool = False):
    snapshot = cache_jobs().snapshot(job_id, exclude=SUMMARY_JOB_DETAILS if compact else ())
    if (snapshot is None or snapshot.get("kind") != SUMMARY_JOB_KIND
        or snapshot.get("basepath") != str(viewer_config().get("basepath", "."))):
        return None
    return snapshot


@bp.route("/bulk/summary/<job_id>")
def bulk_summary_job(job_id: str):
    snapshot = _summary_job_snapshot(job_id)
    if snapshot is None:
        abort(404, description="Summary job is unavailable (it may have expired or the server restarted). Saved summaries remain on the Models page.")
    config = viewer_config()
    path, basepath = str(snapshot["path"]), str(snapshot["basepath"])

    breadcrumb = make_breadcrumb(path)
    if breadcrumb:
        breadcrumb[-1]["path"] = path
        breadcrumb.append({"name": "Summarize", "path": None})
    context = {
        "path": path,
        "breadcrumb": breadcrumb,
        "basepath": basepath,
        "show_all": bool(config.get("show_all", False)),
        "view_query": {},
        # Results must remain viewable even if the source folder disappeared
        # or became unreadable. Summarization pages need no source-file links.
        "quick_links": [],
        "spectrum_view": None,
    }
    response = render_template(
        "models_summary.html",
        columns=SUMMARY_COLUMNS,
        rows=snapshot["rows"],
        skipped=[[item["relpath"], item["reason"]] for item in snapshot["skipped"]],
        failures=snapshot["failures"],
        selected_count=snapshot["total"],
        summary_scope="bulk",
        summary_job=summary_job_progress(snapshot),
        retry_count=len(summary_job_retry_paths(snapshot)) if snapshot["status"] != "running" else 0,
        cache_notice="",
        hr_overlay=load_mamajek_hr_overlay(),
        **context,
    )
    return response, 200, {"Cache-Control": "no-store"}


@bp.route("/bulk/summary/<job_id>/status")
def bulk_summary_job_status(job_id: str):
    snapshot = _summary_job_snapshot(job_id, compact=True)
    if snapshot is None:
        return jsonify({"ok": False, "error": "Summary job is unavailable; it may have expired or the server restarted."}), 404, {"Cache-Control": "no-store"}
    return jsonify({"ok": True, "job": summary_job_progress(snapshot)}), 200, {"Cache-Control": "no-store"}


@bp.route("/bulk/summary/<job_id>/cancel", methods=["POST"])
def bulk_summary_job_cancel(job_id: str):
    if _summary_job_snapshot(job_id, compact=True) is None:
        abort(404)
    cache_jobs().request_cancel(job_id)
    return redirect(url_for("viewer.bulk_summary_job", job_id=job_id), code=303)


@bp.route("/bulk/summary/<job_id>/retry", methods=["POST"])
def bulk_summary_job_retry(job_id: str):
    snapshot = _summary_job_snapshot(job_id)
    if snapshot is None:
        abort(404)
    if snapshot["status"] == "running":
        abort(409, description="Wait for the summary job to stop before retrying.")
    paths = summary_job_retry_paths(snapshot)
    if not paths:
        return redirect(url_for("viewer.bulk_summary_job", job_id=job_id), code=303)
    return _start_summary_job(str(snapshot["path"]), paths,
                              force_refresh=bool(snapshot["force_refresh"]), parent_job_id=job_id)


@bp.route("/models/")
def global_models_summary():
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    summary_cache_db = str(config.get("summary_cache_db", "model_summary_cache.sqlite"))

    rows: list[dict[str, object]] = []
    cache_notice = ""
    try:
        rows = list_model_summaries(
            summary_cache_db,
            basepath=basepath,
        )
        rows = [
            {
                **row,
                "values": summary_table_row(
                    row["summary"], mod_sum_mtime=row["mod_sum_mtime"]
                ),
            }
            for row in rows
        ]
    except Exception:
        cache_notice = "Failed to read summary cache."

    context = {
        "path": "",
        "breadcrumb": [
            {"name": "ROOT", "path": ""},
            {"name": "Models", "path": None},
        ],
        "basepath": basepath,
        "show_all": bool(config.get("show_all", False)),
        "view_query": {},
        "quick_links": [],
        "spectrum_view": None,
    }
    return render_template(
        "models_summary.html",
        columns=SUMMARY_COLUMNS,
        rows=rows,
        skipped=[],
        selected_count=len(rows),
        summary_scope="global",
        summary_history=[summary_job_progress(snapshot) for snapshot in cache_jobs().snapshots(
            kind=SUMMARY_JOB_KIND, basepath=basepath, exclude=SUMMARY_JOB_DETAILS)],
        cache_notice=cache_notice,
        hr_overlay=load_mamajek_hr_overlay(),
        **context,
    )


@bp.route("/bulk/spectra/", defaults={"path": ""}, methods=["GET", "POST"])
@bp.route("/bulk/spectra/<path:path>", methods=["GET", "POST"])
def bulk_spectra(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    lambda_min, lambda_max = spectrum_lambda_bounds(config)

    try:
        directory = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not directory.is_dir():
        abort(404)

    if is_model_context_path(str(directory)):
        abort(400)

    selected_paths = collect_rel_paths(request.values.getlist("selected_models"))
    if not selected_paths:
        return redirect(url_for("viewer.view", path=path))

    view_mode = normalize_spectrum_mode(request.values.get("mode"))
    selected_obs_tokens = collect_obs_tokens(request.values.getlist("obs"))

    warnings: list[str] = []

    valid_dirs, skipped = resolve_selected_model_dirs(basepath, directory, selected_paths)

    combined_traces: list[dict[str, object]] = []
    plotted_models: list[dict[str, str]] = []
    plot_layout: dict[str, object] | None = None
    plot_config: dict[str, object] | None = None
    default_x_scale = "log"
    default_y_scale = "log" if view_mode == "both" else "linear"

    for rel, target in valid_dirs:
        spectrum_files = discover_final_spectrum_files(target)
        if spectrum_files is None:
            skipped.append([rel, "Missing obs_cont and/or obs_fin* files"])
            continue

        fin_files = spectrum_files.get("fin_files")
        if not isinstance(fin_files, list) or not fin_files:
            skipped.append([rel, "No obs_fin* files found"])
            continue
        first_fin = fin_files[0]
        if not isinstance(first_fin, Path):
            skipped.append([rel, "Invalid obs_fin selection"])
            continue

        try:
            continuum = load_obs_spectrum(
                Path(spectrum_files["obs_cont"]),
                lambda_min=lambda_min,
                lambda_max=lambda_max,
            )
            final = load_obs_spectrum(
                first_fin,
                lambda_min=lambda_min,
                lambda_max=lambda_max,
            )
        except Exception as exc:
            skipped.append([rel, f"Spectrum parse failed: {exc}"])
            continue

        model_plot = build_both_plot(continuum, final) if view_mode == "both" else build_normalized_plot(continuum, final)
        if model_plot is None:
            skipped.append([rel, "Insufficient overlapping points for plotting"])
            continue

        traces = model_plot.get("data")
        if not isinstance(traces, list) or not traces:
            skipped.append([rel, "No plot traces were produced"])
            continue

        if plot_layout is None:
            layout_raw = model_plot.get("layout")
            config_raw = model_plot.get("config")
            plot_layout = dict(layout_raw) if isinstance(layout_raw, dict) else {}
            plot_config = dict(config_raw) if isinstance(config_raw, dict) else {}
            default_x_scale = str(model_plot.get("default_x_scale", default_x_scale))
            default_y_scale = str(model_plot.get("default_y_scale", default_y_scale))

        before_count = len(combined_traces)
        model_name = target.name
        for trace_index, trace in enumerate(traces):
            if not isinstance(trace, dict):
                continue

            cloned = dict(trace)
            x_values = trace.get("x")
            y_values = trace.get("y")
            if isinstance(x_values, list):
                cloned["x"] = x_values[:]
            if isinstance(y_values, list):
                cloned["y"] = y_values[:]

            line = cloned.get("line")
            if isinstance(line, dict):
                line = dict(line)
            else:
                line = {}
            line.pop("color", None)
            meta = cloned.get("meta")
            if isinstance(meta, dict):
                meta = dict(meta)
            else:
                meta = {}
            meta["transform_target"] = "model"

            if view_mode == "both":
                if trace_index == 0:
                    cloned["name"] = f"{model_name} final ({first_fin.name})"
                    line["width"] = 1.4
                    meta["plot_role"] = "final"
                else:
                    cloned["name"] = f"{model_name} continuum"
                    line["width"] = 1.1
                    line["dash"] = "dot"
                    meta["plot_role"] = "continuum"
            else:
                cloned["name"] = f"{model_name} ({first_fin.name}/obs_cont)"
                line["width"] = 1.4
                meta["plot_role"] = "final"

            cloned["line"] = line
            cloned["meta"] = meta
            combined_traces.append(cloned)

        if len(combined_traces) > before_count:
            plotted_models.append({"name": model_name, "path": rel, "fin": first_fin.name})

    upload_root = upload_root_path(config)
    upload_entries = list_upload_manifests(upload_root)
    available_by_token = {str(entry.get("token", "")): entry for entry in upload_entries}

    selected_observed_uploads: list[dict[str, object]] = []
    selected_parsed: list[dict[str, object]] = []
    for token in selected_obs_tokens:
        entry = available_by_token.get(token)
        if entry is None:
            warnings.append(f"Uploaded spectrum token '{token}' is not available.")
            continue
        stored_name = str(entry.get("stored_name", ""))
        source_path = upload_root / token / stored_name if stored_name else None
        if source_path is None or not source_path.is_file():
            warnings.append(f"Uploaded spectrum '{entry.get('filename', token)}' file is missing.")
            continue

        upload_flux_mode = str(entry.get("requested_flux_mode", "auto")).strip().lower() or "auto"
        try:
            parsed = parse_uploaded_spectrum(
                source_path,
                flux_mode=upload_flux_mode,
                lambda_min=lambda_min,
                lambda_max=lambda_max,
                observation_type=str(entry.get("observation_type", "")),
            )
        except Exception as exc:
            warnings.append(f"Uploaded spectrum '{entry.get('filename', source_path.name)}' failed to load: {exc}")
            continue
        parsed["name"] = str(entry.get("filename", source_path.name))

        expected_flux = "absolute" if view_mode == "both" else "normalized"
        compatible = [item for item in selected_parsed if item.get("flux_mode") == expected_flux]
        if (parsed.get("flux_mode") == expected_flux and compatible
                and parsed.get("wavelength_medium") != compatible[0].get("wavelength_medium")):
            warnings.append("Observed overlays must share a wavelength convention. Update the Air/Vacuum property on their upload pages or view them separately.")
            continue
        selected_parsed.append(parsed)
        selected_observed_uploads.append(upload_entry_for_display(entry))
        for warning in parsed.get("warnings", []):
            warnings.append(f"Uploaded {entry.get('filename', source_path.name)}: {warning}")

    plot_data: dict[str, object] | None = None
    if combined_traces:
        plot_data = {
            "data": combined_traces,
            "layout": plot_layout or {},
            "config": plot_config or {},
            "default_x_scale": default_x_scale,
            "default_y_scale": default_y_scale,
        }
        for observed_data in selected_parsed:
            observed_trace, observed_warning = build_observed_overlay_trace(observed_data, mode=view_mode)
            if observed_warning:
                warnings.append(observed_warning)
                continue
            if observed_trace is not None:
                plot_data["data"].append(observed_trace)
    else:
        warnings.append("No selected models produced plottable final spectra.")

    selected_lookup = set(selected_obs_tokens)
    available_uploads = []
    for entry in upload_entries:
        display = upload_entry_for_display(entry)
        token = str(display.get("token", ""))
        label = str(display.get("filename", token))
        mode_label = str(display.get("flux_mode", "")) + ", " + str(display.get("wavelength_medium", "air"))
        type_label = str(display.get("observation_type", ""))
        created_label = str(display.get("created_at", ""))
        if type_label:
            display["label"] = f"{label} [{mode_label}, {type_label}] {created_label}".strip()
        else:
            display["label"] = f"{label} [{mode_label}] {created_label}".strip()
        display["selected"] = token in selected_lookup
        available_uploads.append(display)

    mode_urls = {
        "both": bulk_spectra_url(path, selected_models=selected_paths, mode="both", obs_tokens=selected_obs_tokens),
        "normalized": bulk_spectra_url(path, selected_models=selected_paths, mode="normalized", obs_tokens=selected_obs_tokens),
    }
    clear_overlay_url = bulk_spectra_url(path, selected_models=selected_paths, mode=view_mode, obs_tokens=[])

    breadcrumb = make_breadcrumb(path)
    if breadcrumb:
        breadcrumb[-1]["path"] = path
        breadcrumb.append({"name": "Bulk Spectra", "path": None})

    context = {
        "path": path,
        "breadcrumb": breadcrumb,
        "basepath": basepath,
        "show_all": bool(config.get("show_all", False)),
        "view_query": {},
        "quick_links": collect_quick_links(basepath, path),
        "spectrum_view": spectrum_link_context(basepath, path),
    }
    return render_template(
        "bulk_spectrum_view.html",
        selected_models=selected_paths,
        selected_count=len(selected_paths),
        plotted_count=len(plotted_models),
        plotted_models=plotted_models,
        skipped=skipped,
        mode=view_mode,
        plot_data=plot_data,
        warnings=warnings,
        obs_tokens=selected_obs_tokens,
        available_uploads=available_uploads,
        selected_observed_uploads=selected_observed_uploads,
        upload_flux_mode="auto",
        mode_urls=mode_urls,
        clear_overlay_url=clear_overlay_url,
        **context,
    )


@bp.route("/bulk/spectrum-upload/", defaults={"path": ""}, methods=["POST"])
@bp.route("/bulk/spectrum-upload/<path:path>", methods=["POST"])
def bulk_spectrum_upload(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    lambda_min, lambda_max = spectrum_lambda_bounds(config)

    try:
        directory = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not directory.is_dir():
        abort(404)
    if is_model_context_path(str(directory)):
        abort(400)

    selected_paths = collect_rel_paths(request.form.getlist("selected_models"))
    if not selected_paths:
        return redirect(url_for("viewer.view", path=path))

    view_mode = normalize_spectrum_mode(request.form.get("mode"))
    current_obs_tokens = collect_obs_tokens(request.form.getlist("obs"))

    uploaded = request.files.get("observed_file")
    if uploaded is None or not uploaded.filename:
        return bulk_spectra_redirect(
            path,
            selected_models=selected_paths,
            mode=view_mode,
            obs_tokens=current_obs_tokens,
            upload_error="No observed spectrum file was selected.",
        )

    requested_flux_mode = str(request.form.get("flux_mode", "auto")).strip().lower()
    upload_root = upload_root_path(config)
    try:
        manifest = create_upload_bundle(
            upload_root,
            filename=uploaded.filename,
            stream=uploaded.stream,
            flux_mode=requested_flux_mode,
            wavelength_medium=request.form.get("wavelength_medium", "air"),
            lambda_min=lambda_min,
            lambda_max=lambda_max,
        )
    except Exception as exc:
        return bulk_spectra_redirect(
            path,
            selected_models=selected_paths,
            mode=view_mode,
            obs_tokens=current_obs_tokens,
            upload_error=f"Uploaded spectrum could not be parsed: {exc}",
        )

    token = str(manifest["token"])

    selected_tokens = collect_obs_tokens(current_obs_tokens + [token])
    return bulk_spectra_redirect(
        path, selected_models=selected_paths, mode=view_mode, obs_tokens=selected_tokens
    )
