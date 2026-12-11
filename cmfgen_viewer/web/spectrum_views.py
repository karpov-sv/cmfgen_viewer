"""Single-model spectrum display, upload, and fit routes."""

from __future__ import annotations

import math
from pathlib import Path

from flask import abort, jsonify, render_template, request

from .browser import make_breadcrumb
from ..core.paths import resolve_path
from ..model.metadata import build_model_summary_sections, read_model
from ..spectra.observed_spectrum import (
    is_valid_upload_token,
    list_upload_manifests,
    parse_uploaded_spectrum,
    read_upload_manifest,
    remove_upload_bundle,
)
from ..formats.tokens import format_number
from ..spectra.fitting import fit_model_to_observed
from ..spectra.io import discover_final_spectrum_files, load_obs_spectrum
from ..spectra.options import (
    normalize_fit_bounds,
    normalize_fit_wavelength_range,
    normalize_spectrum_mode,
    normalize_transform_params,
    spectrum_lambda_bounds,
)
from ..spectra.plots import (
    build_both_plot,
    build_normalized_plot,
    build_observed_overlay_trace,
    fin_file_label,
    spectrum_data_rows,
)
from ..spectra.upload_service import create_upload_bundle
from .upload_views import upload_entry_for_display
from .view_common import (
    collect_obs_tokens,
    collect_quick_links,
    model_root_relpath,
    spectrum_link_context,
    spectrum_redirect,
    spectrum_url,
    upload_root_path,
    viewer_config,
    bp,
)


@bp.route("/models/spectrum-data")
def model_comparison_spectrum():
    """Load one selected model lazily, using the ordinary spectrum view's data."""
    config = viewer_config()
    try:
        model_dir = resolve_path(str(config.get("basepath", ".")), request.args.get("model", ""))
    except FileNotFoundError:
        return jsonify(error="Model folder not found."), 404
    if not model_dir.is_dir():
        return jsonify(error="Not a model folder."), 404
    mode = request.args.get("mode", "normalized")
    if mode not in {"normalized", "both"}:
        return jsonify(error="Unknown spectrum mode."), 400
    try:
        files = discover_final_spectrum_files(model_dir)
        if files is None:
            return jsonify(error="Missing obs/obs_cont or obs/obs_fin*; compute spectra first."), 404
        final_path = files["fin_files"][0]
        lambda_min, lambda_max = spectrum_lambda_bounds(config)
        continuum = load_obs_spectrum(Path(files["obs_cont"]), lambda_min=lambda_min, lambda_max=lambda_max)
        final = load_obs_spectrum(final_path, lambda_min=lambda_min, lambda_max=lambda_max)
        plot = build_both_plot(continuum, final) if mode == "both" else build_normalized_plot(continuum, final)
    except (OSError, ValueError) as exc:
        return jsonify(error=f"Could not read spectrum: {exc}"), 422
    if plot is None:
        return jsonify(error="Insufficient spectrum points in the configured wavelength range."), 422
    response = jsonify(plot=plot, fin=final_path.name)
    response.headers["Cache-Control"] = "no-store"
    return response


@bp.route("/spectrum-upload/<path:path>", methods=["POST"])
def spectrum_upload(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    lambda_min, lambda_max = spectrum_lambda_bounds(config)

    try:
        target = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not target.is_dir():
        abort(404)

    model_root = model_root_relpath(path, basepath)
    if not model_root:
        abort(404)
    model_dir = resolve_path(basepath, model_root)
    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        abort(404)

    fin_files = [entry.name for entry in spectrum_files["fin_files"]]
    if not fin_files:
        abort(404)

    selected_fin = request.form.get("fin", "").strip()
    if selected_fin not in fin_files:
        selected_fin = fin_files[0]
    view_mode = normalize_spectrum_mode(request.form.get("mode"))
    current_obs_tokens = collect_obs_tokens(request.form.getlist("obs"))
    transform_params = normalize_transform_params(request.form.to_dict(flat=True))
    fit_wavelength_inputs = {
        "min": str(request.form.get("fit_lambda_min", "")).strip(),
        "max": str(request.form.get("fit_lambda_max", "")).strip(),
    }

    uploaded = request.files.get("observed_file")
    if uploaded is None or not uploaded.filename:
        return spectrum_redirect(
            model_root,
            fin=selected_fin,
            mode=view_mode,
            obs_tokens=current_obs_tokens,
            upload_error="No observed spectrum file was selected.",
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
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
        return spectrum_redirect(
            model_root,
            fin=selected_fin,
            mode=view_mode,
            obs_tokens=current_obs_tokens,
            upload_error=f"Uploaded spectrum could not be parsed: {exc}",
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
        )

    token = str(manifest["token"])

    selected_tokens = collect_obs_tokens(current_obs_tokens + [token])
    return spectrum_redirect(
        model_root,
        fin=selected_fin,
        mode=view_mode,
        obs_tokens=selected_tokens,
        transform_params=transform_params,
        fit_wavelength_inputs=fit_wavelength_inputs,
    )


@bp.route("/spectrum-upload/remove/<path:path>", methods=["POST"])
def spectrum_upload_remove(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))

    try:
        target = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not target.is_dir():
        abort(404)

    model_root = model_root_relpath(path, basepath)
    if not model_root:
        abort(404)
    model_dir = resolve_path(basepath, model_root)
    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        abort(404)
    fin_files = [entry.name for entry in spectrum_files["fin_files"]]
    if not fin_files:
        abort(404)

    selected_fin = request.form.get("fin", "").strip()
    if selected_fin not in fin_files:
        selected_fin = fin_files[0]
    view_mode = normalize_spectrum_mode(request.form.get("mode"))
    transform_params = normalize_transform_params(request.form.to_dict(flat=True))
    fit_wavelength_inputs = {
        "min": str(request.form.get("fit_lambda_min", "")).strip(),
        "max": str(request.form.get("fit_lambda_max", "")).strip(),
    }

    token = request.form.get("token", "").strip() or request.form.get("obs", "").strip()
    upload_root = upload_root_path(config)
    if is_valid_upload_token(token) and read_upload_manifest(upload_root, token) is not None:
        remove_upload_bundle(upload_root, token)

    remaining = collect_obs_tokens(request.form.getlist("obs"))
    remaining = [item for item in remaining if item != token]
    return spectrum_redirect(
        model_root,
        fin=selected_fin,
        mode=view_mode,
        obs_tokens=remaining,
        transform_params=transform_params,
        fit_wavelength_inputs=fit_wavelength_inputs,
    )


@bp.route("/spectrum-fit/<path:path>", methods=["POST"])
def spectrum_fit(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    lambda_min, lambda_max = spectrum_lambda_bounds(config)

    try:
        target = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not target.is_dir():
        abort(404)

    model_root = model_root_relpath(path, basepath)
    if not model_root:
        abort(404)
    model_dir = resolve_path(basepath, model_root)
    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        abort(404)
    fin_files = [entry.name for entry in spectrum_files["fin_files"]]
    if not fin_files:
        abort(404)

    selected_fin = request.form.get("fin", "").strip()
    if selected_fin not in fin_files:
        selected_fin = fin_files[0]
    view_mode = normalize_spectrum_mode(request.form.get("mode"))
    selected_obs_tokens = collect_obs_tokens(request.form.getlist("obs"))
    transform_params = normalize_transform_params(request.form.to_dict(flat=True))
    fit_bounds = normalize_fit_bounds(request.form.to_dict(flat=True), mode=view_mode)
    async_requested = (
        request.form.get("async", "").strip() == "1"
        or request.headers.get("X-Requested-With", "").strip().lower() == "xmlhttprequest"
    )
    fit_wavelength_inputs = {
        "min": str(request.form.get("fit_lambda_min", "")).strip(),
        "max": str(request.form.get("fit_lambda_max", "")).strip(),
    }
    fit_wavelength_range, fit_wavelength_error = normalize_fit_wavelength_range(
        request.form.to_dict(flat=True),
        configured_min=lambda_min,
        configured_max=lambda_max,
    )
    if fit_wavelength_error:
        if async_requested:
            return jsonify({"ok": False, "error": fit_wavelength_error}), 400
        return spectrum_redirect(
            model_root,
            fin=selected_fin,
            mode=view_mode,
            obs_tokens=selected_obs_tokens,
            upload_error=fit_wavelength_error,
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
        )
    effective_lambda_min = fit_wavelength_range[0] if fit_wavelength_range is not None else lambda_min
    effective_lambda_max = fit_wavelength_range[1] if fit_wavelength_range is not None else lambda_max

    def fit_error_response(message: str, *, status_code: int = 400):
        if async_requested:
            return jsonify({"ok": False, "error": message}), status_code
        return spectrum_redirect(
            model_root,
            fin=selected_fin,
            mode=view_mode,
            obs_tokens=selected_obs_tokens,
            upload_error=message,
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
        )

    fit_token = request.form.get("fit_obs_token", "").strip()
    if not is_valid_upload_token(fit_token):
        return fit_error_response("Choose an observed overlay to fit.")
    if fit_token not in selected_obs_tokens:
        return fit_error_response("The selected observed overlay is not currently active.")

    upload_root = upload_root_path(config)
    entries = {str(item.get("token", "")): item for item in list_upload_manifests(upload_root)}
    selected_entry = entries.get(fit_token)
    if selected_entry is None:
        return fit_error_response("Selected observed overlay is no longer available.")

    stored_name = str(selected_entry.get("stored_name", ""))
    source_path = upload_root / fit_token / stored_name if stored_name else None
    if source_path is None or not source_path.is_file():
        return fit_error_response("Selected observed overlay file is missing.")

    upload_flux_mode = str(selected_entry.get("requested_flux_mode", "auto")).strip().lower() or "auto"
    try:
        observed = parse_uploaded_spectrum(
            source_path,
            flux_mode=upload_flux_mode,
            lambda_min=effective_lambda_min,
            lambda_max=effective_lambda_max,
            observation_type=str(selected_entry.get("observation_type", "")),
        )
    except Exception as exc:
        return fit_error_response(f"Could not load selected observed overlay: {exc}")
    observed["name"] = str(selected_entry.get("filename", source_path.name))

    continuum = load_obs_spectrum(
        Path(spectrum_files["obs_cont"]),
        lambda_min=effective_lambda_min,
        lambda_max=effective_lambda_max,
    )
    final = load_obs_spectrum(
        Path(spectrum_files["obs_dir"]) / selected_fin,
        lambda_min=effective_lambda_min,
        lambda_max=effective_lambda_max,
    )

    initial_params = {
        "redshift": transform_params["redshift"],
        "broadening_km_s": transform_params["broadening_km_s"],
        "ebv": transform_params["ebv"],
        "distance_kpc": transform_params["distance_kpc"],
    }
    best_params, metrics, fit_error = fit_model_to_observed(
        continuum,
        final,
        observed,
        mode=view_mode,
        initial_params=initial_params,
        bounds_override=fit_bounds,
    )
    if fit_error or best_params is None:
        return fit_error_response(f"Fit failed: {fit_error or 'unknown error'}")
    current_entry = read_upload_manifest(upload_root, fit_token) or {}
    if current_entry.get("wavelength_medium", "air") != observed.get("wavelength_medium"):
        return fit_error_response("Upload wavelength convention changed during fitting; rerun the fit.")

    fitted_transform = {
        "redshift": best_params["redshift"],
        "broadening_km_s": best_params["broadening_km_s"],
        "ebv": best_params["ebv"],
        "distance_kpc": best_params["distance_kpc"],
    }
    label = str(observed.get("name", fit_token))
    if view_mode == "both":
        fit_notice = (
            f"Fit completed vs {label}: "
            f"z={format_number(best_params['redshift'])}, "
            f"sigma={format_number(best_params['broadening_km_s'])} km/s, "
            f"E(B-V)={format_number(best_params['ebv'])}, "
            f"d={format_number(best_params['distance_kpc'])} kpc."
        )
    else:
        fit_notice = (
            f"Fit completed vs {label}: "
            f"z={format_number(best_params['redshift'])}, "
            f"sigma={format_number(best_params['broadening_km_s'])} km/s."
        )
    if isinstance(metrics, dict):
        rmse = metrics.get("rmse")
        nfev = metrics.get("nfev")
        if isinstance(rmse, int | float) and math.isfinite(float(rmse)):
            fit_notice += f" RMSE={format_number(float(rmse))}."
        if isinstance(nfev, int):
            fit_notice += f" Iter={nfev}."
        if metrics.get("chi2_weighting") == "spectrum_flux_err_weighted":
            provided = metrics.get("spectrum_flux_err_provided_points")
            fallback = metrics.get("spectrum_flux_err_fallback_points")
            fit_notice += " Weighted by uploaded flux errors"
            if isinstance(provided, int) and isinstance(fallback, int):
                fit_notice += f" ({provided} provided, {fallback} fallback)"
            fit_notice += "."

    if async_requested:
        payload: dict[str, object] = {
            "ok": True,
            "fit_notice": fit_notice,
            "transform_params": fitted_transform,
        }
        if isinstance(metrics, dict):
            payload["metrics"] = metrics
        return jsonify(payload)

    return spectrum_redirect(
        model_root,
        fin=selected_fin,
        mode=view_mode,
        obs_tokens=selected_obs_tokens,
        transform_params=fitted_transform,
        fit_notice=fit_notice,
        fit_wavelength_inputs=fit_wavelength_inputs,
    )


@bp.route("/spectrum/<path:path>")
def spectrum(path: str):
    config = viewer_config()
    basepath = str(config.get("basepath", "."))
    lambda_min, lambda_max = spectrum_lambda_bounds(config)

    try:
        target = resolve_path(basepath, path)
    except FileNotFoundError:
        abort(404)
    if not target.is_dir():
        abort(404)

    model_root = model_root_relpath(path, basepath)
    if not model_root:
        abort(404)
    model_dir = resolve_path(basepath, model_root)

    spectrum_files = discover_final_spectrum_files(model_dir)
    if spectrum_files is None:
        abort(404)

    fin_files = [entry.name for entry in spectrum_files["fin_files"]]
    if not fin_files:
        abort(404)

    selected_fin = request.args.get("fin", "").strip()
    if selected_fin not in fin_files:
        selected_fin = fin_files[0]

    view_mode = normalize_spectrum_mode(request.args.get("mode"))
    transform_params = normalize_transform_params(request.args.to_dict(flat=True))
    selected_obs_tokens = collect_obs_tokens(request.args.getlist("obs"))
    fit_wavelength_inputs = {
        "min": str(request.args.get("fit_lambda_min", "")).strip(),
        "max": str(request.args.get("fit_lambda_max", "")).strip(),
    }

    warnings: list[str] = []

    upload_root = upload_root_path(config)
    upload_entries = list_upload_manifests(upload_root)
    available_upload_entries = upload_entries

    available_by_token = {str(entry.get("token", "")): entry for entry in available_upload_entries}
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
        parsed["token"] = token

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

    continuum = load_obs_spectrum(
        Path(spectrum_files["obs_cont"]),
        lambda_min=lambda_min,
        lambda_max=lambda_max,
    )
    final = load_obs_spectrum(
        Path(spectrum_files["obs_dir"]) / selected_fin,
        lambda_min=lambda_min,
        lambda_max=lambda_max,
    )
    plot_data = build_both_plot(continuum, final) if view_mode == "both" else build_normalized_plot(continuum, final)

    if plot_data is None:
        warnings.append("Plot generation failed: insufficient overlapping spectrum points.")
    else:
        for observed_data in selected_parsed:
            observed_trace, observed_warning = build_observed_overlay_trace(observed_data, mode=view_mode)
            if observed_warning:
                warnings.append(observed_warning)
                continue
            if observed_trace is not None:
                plot_data["data"].append(observed_trace)

    breadcrumb = make_breadcrumb(model_root)
    if breadcrumb:
        breadcrumb[-1]["path"] = model_root
        breadcrumb.append({"name": "Final Spectrum", "path": None})

    model_summary_sections = build_model_summary_sections(read_model(model_dir))
    fin_options = [{"name": name, "label": fin_file_label(name)} for name in fin_files]
    selected_lookup = set(selected_obs_tokens)
    available_uploads = []
    for entry in available_upload_entries:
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
        "both": spectrum_url(
            model_root,
            fin=selected_fin,
            mode="both",
            obs_tokens=selected_obs_tokens,
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
        ),
        "normalized": spectrum_url(
            model_root,
            fin=selected_fin,
            mode="normalized",
            obs_tokens=selected_obs_tokens,
            transform_params=transform_params,
            fit_wavelength_inputs=fit_wavelength_inputs,
        ),
    }
    clear_overlay_url = spectrum_url(
        model_root,
        fin=selected_fin,
        mode=view_mode,
        obs_tokens=[],
        transform_params=transform_params,
        fit_wavelength_inputs=fit_wavelength_inputs,
    )

    fit_candidates: list[dict[str, str]] = []
    for parsed in selected_parsed:
        token = str(parsed.get("token", ""))
        if not token:
            continue
        flux_mode = str(parsed.get("flux_mode", "")).strip().lower()
        observation_type = str(parsed.get("observation_type", "spectrum")).strip().lower()
        if view_mode == "both" and flux_mode != "absolute":
            continue
        if view_mode == "normalized" and flux_mode != "normalized":
            continue
        label = str(parsed.get("name", token))
        fit_candidates.append({"token": token, "label": f"{label} [{flux_mode}, {observation_type}]"})

    selected_fit_token = request.args.get("fit_obs", "").strip()
    if not any(item["token"] == selected_fit_token for item in fit_candidates):
        selected_fit_token = fit_candidates[0]["token"] if fit_candidates else ""

    fit_bounds = normalize_fit_bounds(request.args.to_dict(flat=True), mode=view_mode)

    context = {
        "path": model_root,
        "breadcrumb": breadcrumb,
        "basepath": basepath,
        "show_all": bool(config.get("show_all", False)),
        "view_query": {},
        "quick_links": collect_quick_links(basepath, model_root),
        "spectrum_view": spectrum_link_context(basepath, model_root),
    }
    return render_template(
        "spectrum_view.html",
        model_name=model_dir.name,
        selected_fin=selected_fin,
        fin_options=fin_options,
        mode=view_mode,
        plot_data=plot_data,
        model_summary_sections=model_summary_sections,
        spectrum_summary_rows=spectrum_data_rows(continuum, final),
        warnings=warnings,
        obs_tokens=selected_obs_tokens,
        available_uploads=available_uploads,
        selected_observed_uploads=selected_observed_uploads,
        fit_candidates=fit_candidates,
        selected_fit_token=selected_fit_token,
        fit_bounds=fit_bounds,
        fit_wavelength_inputs=fit_wavelength_inputs,
        upload_flux_mode="auto",
        mode_urls=mode_urls,
        clear_overlay_url=clear_overlay_url,
        transform_params=transform_params,
        **context,
    )
