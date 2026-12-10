"""Preparation, readiness, and result handling for LTE/hydro calculations."""

from __future__ import annotations

import hashlib
import math
import os
import re
import shutil
import stat
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from .workflow_permissions import copy_readable, copy_working_file, mkdir_readable, readable_mode
from .lte_cleanup import (
    LteCleanupError,
    archive_lte_temporaries,
    inspect_lte_cleanup,
    restore_lte_temporaries,
    validate_lte_cleanup,
)
from .recovery_files import compact_recovery
from .core.paths import resolve_path
from .model_detection import is_model_directory
from .control_files import control_occurrences as _control_occurrences
from .hydro_lte_alignment import preview_lte_hydro_alignment, apply_lte_hydro_alignment
from .lte_hydro_diagnostics import inspect_lte_diagnostics, inspect_wind_hyd_diagnostics
from .model_editor import (
    MODEL_EDITOR_BACKUP_DIR,
    ModelEditorError,
    load_model_parameter_file,
    mark_model_inputs_modified,
    save_model_parameter_edit,
)
from .model_runtime import inspect_workflow_runtime
from .model_activity import inspect_model_activity, model_mutation_guard
from .process_monitor import snapshot_native_processes
from .model_templates import resolve_model_template
from .workflow_preflight import inspect_stage_preflight
from .workflow_plan import external_stage_command
from .model_staging import MODEL_WRITE_LOCK, is_sn_model_directory
from .formats.tokens import parse_float_token


class ModelWorkflowError(ValueError):
    """Raised when an LTE/hydro workflow action is unavailable or unsafe."""


ROOT_REQUIRED_INPUTS = ("VADAT", "MODEL_SPEC")
ROOT_OPTIONAL_INPUTS = ("clean.sh", "RVSIG_COL")
LTE_INPUTS = ("VADAT", "MODEL_SPEC", "GRID_PARAMS")
LTE_OUTPUT = "ROSSELAND_LTE_TAB"
HYDRO_OUTPUT = "RVSIG_COL_NEW"
MAIN_STATE_FILES = (
    "POINT1",
    "POINT2",
    "SCRTEMP",
    "NEW_POINT1",
    "NEW_POINT2",
    "NEW_SCRTEMP",
    "MODEL",
    "RVTJ",
    "MOD_SUM",
    "EDDFACTOR",
    "EDDFACTOR_INFO",
    "ES_J_CONV",
    "ES_J_CONV_INFO",
    "J_COMP",
    "MEANOPAC",
    "TRANS_INFO",
)
LTE_QUICK_CONTROLS: dict[str, tuple[dict[str, str], ...]] = {
    "VADAT": (
        {
            "key": "TEFF",
            "label": "Effective temperature",
            "kind": "float",
            "comment": "Effective temperature for LTE structure",
        },
        {
            "key": "LOGG",
            "label": "Surface gravity",
            "kind": "float",
            "comment": "Surface gravity for LTE structure",
        },
        {
            "key": "CHK_NG",
            "label": "Check NG corrections",
            "kind": "boolean",
            "default": "F",
            "comment": "Check whether NG acceleration made a reasonable temperature correction",
        },
    ),
    "MODEL_SPEC": (
        {
            "key": "ND",
            "label": "Depth points",
            "kind": "positive_integer",
            "comment": "Number of depth points",
        },
        {
            "key": "NC",
            "label": "Core rays",
            "kind": "nonnegative_integer",
            "comment": "Number of core rays",
        },
        {
            "key": "NP",
            "label": "Impact parameters",
            "kind": "positive_integer",
            "comment": "Number of impact parameters (ND+NC)",
        },
    ),
}
RESULT_QUICK_CONTROLS: dict[str, tuple[dict[str, str], ...]] = {
    "HYDRO_PARAMS": (
        {
            "key": "REF_R",
            "label": "Reference radius",
            "kind": "float",
            "comment": "Reference radius adjusted to match the intended luminosity",
            "help": "Adjust when the generated luminosity is wrong, then rerun wind_hyd.",
        },
    ),
}
RVSIG_SUMMARY_PATTERNS: tuple[tuple[str, str, str, str], ...] = (
    (
        "teff",
        "Effective temperature",
        r"Effective temperature \(10\^4 K\) is:\s*(\S+)",
        "10⁴ K",
    ),
    ("logg", "Surface gravity", r"Log surface gravity \(cgs\) is:\s*(\S+)", "dex"),
    ("core_radius", "Core radius", r"Core radius \(10\^10 cm\) is:\s*(\S+)", "10¹⁰ cm"),
    (
        "reference_radius",
        "Reference radius",
        r"Reference radius \(10\^10 cm\) is:\s*(\S+)",
        "10¹⁰ cm",
    ),
    ("luminosity", "Luminosity", r"Luminosity \(Lsun\) is:\s*(\S+)", "L☉"),
    ("mass", "Mass", r"Mass \(Msun\) of star is:\s*(\S+)", "M☉"),
    ("mass_loss", "Mass-loss rate", r"Mass loss rate \(Msun/yr\) is:\s*(\S+)", "M☉/yr"),
    (
        "mean_atomic_mass",
        "Mean atomic mass",
        r"Mean atomic mass \(amu\) is:\s*(\S+)",
        "amu",
    ),
    ("eddington", "Eddington parameter", r"Eddington parameter is:\s*(\S+)", ""),
    ("atom_density", "Atom density", r"Atom density is:\s*(\S+)", "cm⁻³"),
    (
        "radius_ratio",
        "Radius ratio (RMAX)",
        r"Ratio of inner to outer radius is:\s*(\S+)",
        "",
    ),
)


def _resolve_model(basepath: str, model_relpath: str) -> tuple[str, Path]:
    text = str(model_relpath).strip()
    rel = Path(text)
    if not text or text in {".", "/"} or rel.is_absolute() or ".." in rel.parts:
        raise ModelWorkflowError("Model path must remain under the configured root.")
    normalized = Path(*(part for part in rel.parts if part not in {"", "."})).as_posix()
    try:
        model_dir = resolve_path(basepath, normalized)
    except FileNotFoundError as exc:
        raise ModelWorkflowError("Model directory was not found.") from exc
    if not is_model_directory(model_dir):
        raise ModelWorkflowError("Path is not a recognized CMFGEN model directory.")
    if is_sn_model_directory(model_dir):
        raise ModelWorkflowError("LTE/hydro preparation is not supported for SN models.")
    return normalized, model_dir


def _regular_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _file_state(path: Path, *, dependencies: tuple[Path, ...] = ()) -> dict[str, object]:
    exists = _regular_file(path)
    modified_ns = 0
    size = 0
    if exists:
        try:
            info = path.stat()
            modified_ns = info.st_mtime_ns
            size = info.st_size
        except OSError:
            exists = False
    dependency_times: list[int] = []
    for dependency in dependencies:
        if not _regular_file(dependency):
            continue
        try:
            dependency_times.append(dependency.stat().st_mtime_ns)
        except OSError:
            pass
    fresh = bool(exists and (not dependency_times or modified_ns >= max(dependency_times)))
    return {
        "name": path.name,
        "path": str(path),
        "exists": exists,
        "size": size,
        "modified_ns": modified_ns,
        "fresh": fresh,
        "stale": bool(exists and not fresh),
    }


def _preparation_templates(model_dir: Path, template_root=None) -> list[dict]:
    return [
        {"name": name, **resolve_model_template(
            model_dir, relative, template_root=template_root,
        )}
        for name, relative in (("GRID_PARAMS", "lte/GRID_PARAMS"),
                               ("ltebat.sh", "lte/ltebat.sh"),
                               ("HYDRO_PARAMS", "lte/HYDRO_PARAMS"),
                               ("clean.sh", "clean.sh"))
    ]


def _same_contents(left: Path, right: Path) -> bool:
    if not _regular_file(left) or not _regular_file(right):
        return False
    try:
        if left.stat().st_size != right.stat().st_size:
            return False
        left_hash = hashlib.sha256(left.read_bytes()).digest()
        return left_hash == hashlib.sha256(right.read_bytes()).digest()
    except OSError:
        return False


def _missing_control_keys(path: Path, keys: tuple[str, ...]) -> list[str]:
    if not _regular_file(path):
        return list(keys)
    try:
        contents = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return list(keys)
    present = set(_control_occurrences(contents))
    return [key for key in keys if key.upper() not in present]


def _control_numeric_values(path: Path) -> dict[str, float]:
    if not _regular_file(path):
        return {}
    try:
        contents = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    values: dict[str, float] = {}
    for key, matches in _control_occurrences(contents).items():
        if len(matches) != 1:
            continue
        parsed = parse_float_token(str(matches[0]["value"]))
        if parsed is not None and float("-inf") < parsed < float("inf"):
            values[key] = parsed
    return values


def _format_workflow_number(value: float) -> str:
    absolute = abs(value)
    if absolute and (absolute >= 1.0e5 or absolute < 1.0e-3):
        return f"{value:.6e}"
    return f"{value:.7g}"


def _comparison_row(
    *,
    label: str,
    generated: float,
    configured: float | None,
    configured_source: str,
    unit: str,
    difference_kind: str = "percent",
) -> dict[str, object]:
    difference = "—"
    status = ""
    if configured is not None:
        if difference_kind == "absolute":
            delta = generated - configured
            difference = f"{delta:+.5g}"
            status = "success" if abs(delta) <= 1.0e-4 else "warning"
        elif configured != 0:
            percentage = 100.0 * (generated - configured) / abs(configured)
            difference = f"{percentage:+.4g}%"
            absolute_percentage = abs(percentage)
            status = "success" if absolute_percentage <= 0.5 else "warning" if absolute_percentage <= 2 else "danger"
        else:
            difference = f"{generated - configured:+.5g}"
            status = "success" if generated == configured else "danger"
    return {
        "label": label,
        "generated": _format_workflow_number(generated),
        "configured": _format_workflow_number(configured) if configured is not None else "—",
        "configured_source": configured_source,
        "difference": difference,
        "unit": unit,
        "status": status,
    }


def rvsig_generated_values(rvsig: Path) -> tuple[dict[str, float], dict[str, tuple[str, str]]]:
    try:
        contents = rvsig.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}, {}
    generated: dict[str, float] = {}
    metadata: dict[str, tuple[str, str]] = {}
    for key, label, pattern, unit in RVSIG_SUMMARY_PATTERNS:
        match = re.search(pattern, contents, flags=re.IGNORECASE)
        if match is None:
            continue
        parsed = parse_float_token(match.group(1))
        if parsed is None or not (float("-inf") < parsed < float("inf")):
            continue
        generated[key] = parsed
        metadata[key] = (label, unit)
    depth_match = re.search(r"^\s*(\d+)\s*!\s*Number of depth points", contents, flags=re.MULTILINE)
    if depth_match is not None:
        generated["depth_points"] = float(depth_match.group(1))
        metadata["depth_points"] = ("Depth points", "")
    return generated, metadata


def _rvsig_result_summary(lte_dir: Path) -> dict[str, object] | None:
    rvsig = lte_dir / HYDRO_OUTPUT
    if not _regular_file(rvsig):
        return None
    generated, metadata = rvsig_generated_values(rvsig)

    hydro = _control_numeric_values(lte_dir / "HYDRO_PARAMS")
    vadat = _control_numeric_values(lte_dir / "VADAT")
    comparisons: list[dict[str, object]] = []
    comparison_specs = (
        ("luminosity", vadat.get("LSTAR"), "VADAT [LSTAR]", "percent"),
        ("radius_ratio", vadat.get("RMAX"), "VADAT [RMAX]", "percent"),
        ("core_radius", vadat.get("RSTAR"), "VADAT [RSTAR]", "percent"),
        ("teff", vadat.get("TEFF"), "VADAT [TEFF]", "percent"),
        ("logg", vadat.get("LOGG"), "VADAT [LOGG]", "absolute"),
        ("reference_radius", hydro.get("REF_R"), "HYDRO_PARAMS [REF_R]", "percent"),
        ("mass", vadat.get("MASS"), "VADAT [MASS]", "percent"),
        ("mass_loss", vadat.get("MDOT"), "VADAT [MDOT]", "percent"),
    )
    compared_keys: set[str] = set()
    for key, configured, source, difference_kind in comparison_specs:
        if key not in generated:
            continue
        label, unit = metadata[key]
        row = _comparison_row(
            label=label,
            generated=generated[key],
            configured=configured,
            configured_source=source,
            unit=unit,
            difference_kind=difference_kind,
        )
        row["synchronized_on_promotion"] = key in {"radius_ratio", "core_radius"}
        if row["synchronized_on_promotion"]:
            row["status"] = "info"
        comparisons.append(row)
        compared_keys.add(key)
    diagnostics = [
        {
            "label": metadata[key][0],
            "value": _format_workflow_number(value),
            "unit": metadata[key][1],
        }
        for key, value in generated.items()
        if key not in compared_keys
    ]
    if not comparisons and not diagnostics:
        return None
    return {
        "comparisons": comparisons,
        "diagnostics": diagnostics,
        "has_mismatch": any(row["status"] in {"warning", "danger"} for row in comparisons),
    }


def _hydro_parameter_alignment(basepath: str, model_relpath: str) -> dict[str, object]:
    """Preview actual wind_hyd inputs against the intended LTE/VADAT model."""
    preview: dict[str, object] = {"rows": [], "issues": [], "ready": False, "has_mismatch": False}
    try:
        records = {
            name: load_model_parameter_file(
                basepath, model_relpath=f"{model_relpath}/lte", file_relpath=name,
            )
            for name in ("VADAT", "HYDRO_PARAMS")
        }
    except ModelEditorError as exc:
        preview["issues"] = [str(exc)]
        return preview
    return hydro_alignment_from_records(records)


def hydro_alignment_from_records(records: dict[str, dict]) -> dict[str, object]:
    """Shared calculation for a prepared workspace or newly copied staging files."""
    preview = {"rows": [], "issues": [], "ready": False, "has_mismatch": False}
    issues = preview["issues"]
    occurrences = {name: _control_occurrences(str(record["contents"])) for name, record in records.items()}

    def number(filename: str, key: str, *, positive: bool = True) -> float | None:
        matches = occurrences[filename].get(key, [])
        value = parse_float_token(str(matches[0]["value"])) if len(matches) == 1 else None
        if value is None or not math.isfinite(value) or (positive and value <= 0):
            issues.append(f"{filename} [{key}] requires one finite {'positive ' if positive else ''}number.")
            return None
        return value

    values: dict[str, str] = {}

    def add(key: str, proposed: float, source: str, *, absolute: bool = False) -> None:
        current = number("HYDRO_PARAMS", key, positive=key not in {"LOG_G", "MDOT"})
        row = _comparison_row(
            label=key, generated=proposed, configured=current,
            configured_source=source, unit="", difference_kind="absolute" if absolute else "percent",
        )
        row["changed"] = current is None or not math.isclose(current, proposed, rel_tol=1e-9, abs_tol=1e-12)
        preview["rows"].append(row)
        values[key] = f"{proposed:.12g}"

    for target, source in (("LOG_G", "LOGG"), ("TEFF", "TEFF"), ("MDOT", "MDOT"), ("VINF", "VINF"), ("BETA", "BETA")):
        value = number("VADAT", source, positive=source not in {"LOGG", "MDOT"})
        if value is not None:
            if source == "MDOT" and value < 0:
                issues.append("VADAT [MDOT] cannot be negative.")
            add(target, value, f"VADAT [{source}]", absolute=source == "LOGG")

    luminosity = number("VADAT", "LSTAR")
    teff = number("VADAT", "TEFF")
    old_reference = number("HYDRO_PARAMS", "REF_R")
    connection = number("HYDRO_PARAMS", "CON_R")
    if luminosity is not None and teff is not None:
        # Invert the luminosity expression used in wind_hyd's output header.
        try:
            reference = 6.9599 * math.sqrt(luminosity) * (0.5770 / teff) ** 2
            scaled_connection = connection * (reference / old_reference) if connection is not None and old_reference is not None else None
            if not math.isfinite(reference) or reference <= 0 or (scaled_connection is not None and (not math.isfinite(scaled_connection) or scaled_connection <= 0)):
                raise ValueError
        except (OverflowError, ValueError, ZeroDivisionError):
            issues.append("LSTAR and TEFF do not yield a finite positive reference radius.")
        else:
            add("REF_R", reference, "Derived from VADAT [LSTAR] and [TEFF]")
            if scaled_connection is not None:
                add("CON_R", scaled_connection, "Preserve the current CON_R / REF_R ratio; review this estimate")

    for key, expected in (("OLD_MOD", "F"), ("OLD_V", "F"), ("WIND_PRES", "T")):
        matches = occurrences["HYDRO_PARAMS"].get(key, [])
        if len(matches) != 1 or str(matches[0]["value"]).upper() != expected:
            issues.append(f"Automatic alignment supports HYDRO_PARAMS [{key}] = {expected}; review other hydro modes manually.")
    preview.update({
        "values": values,
        "digest": hashlib.sha256((str(records["VADAT"]["digest"]) + str(records["HYDRO_PARAMS"]["digest"])).encode()).hexdigest(),
        "file_digests": {name: record["digest"] for name, record in records.items()},
        "has_changes": any(row["changed"] for row in preview["rows"]),
        "has_mismatch": any(row["status"] in {"warning", "danger"} for row in preview["rows"]),
        "ready": not issues,
    })
    return preview


def align_hydro_parameters(basepath: str, *, model_relpath: str, expected_digest: str) -> dict[str, object]:
    """Apply a reviewed preview, checking both source and target under the model lock."""
    normalized, model_dir = _resolve_model(basepath, model_relpath)
    with MODEL_WRITE_LOCK, model_mutation_guard(model_dir, ModelWorkflowError):
        preview = _hydro_parameter_alignment(basepath, normalized)
        if not preview["ready"]:
            raise ModelWorkflowError(" ".join(preview["issues"]))
        if not expected_digest or preview["digest"] != expected_digest:
            raise ModelWorkflowError("VADAT or HYDRO_PARAMS changed since the preview. Reload and review the new values.")
        if not preview["has_changes"]:
            raise ModelWorkflowError("HYDRO_PARAMS already uses the proposed VADAT parameters.")
        try:
            record = load_model_parameter_file(basepath, model_relpath=f"{normalized}/lte", file_relpath="HYDRO_PARAMS")
            values = preview["values"]
            definitions = {"HYDRO_PARAMS": tuple({"key": key, "comment": "Aligned with LTE/VADAT"} for key in values)}
            updated = updated_control_contents(
                str(record["contents"]), "HYDRO_PARAMS", values,
                definitions_by_file=definitions, marker_label="VADAT alignment",
            )
            target = Path(str(record["path"]))
            for name, digest in preview["file_digests"].items():
                if hashlib.sha256((target.parent / name).read_bytes()).hexdigest() != digest:
                    raise ModelWorkflowError("VADAT or HYDRO_PARAMS changed while saving. Reload and review the new values.")
            info = target.stat()
            backup_dir = model_dir / MODEL_EDITOR_BACKUP_DIR / "hydro-alignment" / datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
            mkdir_readable(model_dir / MODEL_EDITOR_BACKUP_DIR, exist_ok=True)
            mkdir_readable(backup_dir, parents=True, exist_ok=False)
            copy_readable(target, backup_dir / "HYDRO_PARAMS")
            _atomic_write(target, updated.encode("utf-8"), stat.S_IMODE(info.st_mode))
            backup_relpath = backup_dir.relative_to(model_dir).as_posix()
            mark_model_inputs_modified(model_dir, file_relpath="lte/HYDRO_PARAMS", backup_relpath=backup_relpath)
        except (ModelEditorError, OSError) as exc:
            raise ModelWorkflowError(f"Could not align HYDRO_PARAMS: {exc}") from exc
    return {"backup_relpath": backup_relpath}


def align_hydro_lte_composition(basepath: str, *, model_relpath: str, expected_digest: str) -> dict:
    _, model_dir = _resolve_model(basepath, model_relpath)
    with MODEL_WRITE_LOCK, model_mutation_guard(model_dir, ModelWorkflowError):
        try:
            return apply_lte_hydro_alignment(model_dir, expected_digest)
        except (ValueError, OSError) as exc:
            raise ModelWorkflowError(str(exc)) from exc


def _quick_control_cards(
    basepath: str,
    model_relpath: str,
    *,
    definitions_by_file: dict[str, tuple[dict[str, str], ...]],
    field_prefix: str,
) -> list[dict[str, object]]:
    cards: list[dict[str, object]] = []
    for filename, definitions in definitions_by_file.items():
        try:
            record = load_model_parameter_file(
                basepath,
                model_relpath=f"{model_relpath}/lte",
                file_relpath=filename,
            )
        except ModelEditorError:
            continue
        occurrences = _control_occurrences(str(record["contents"]))
        fields: list[dict[str, object]] = []
        issues: list[str] = []
        for definition in definitions:
            key = definition["key"]
            matches = occurrences.get(key, [])
            if len(matches) > 1:
                issues.append(f"[{key}] occurs more than once; resolve it in the text editor.")
            fields.append(
                {
                    **definition,
                    "value": (
                        str(matches[0]["value"])
                        if len(matches) == 1
                        else str(definition.get("default", ""))
                    ),
                    "exists": len(matches) == 1,
                    "field_name": f"{field_prefix}:{key}",
                }
            )
        cards.append(
            {
                "file_relpath": filename,
                "digest": str(record["digest"]),
                "fields": fields,
                "issues": issues,
                "can_save": not issues,
            }
        )
    return cards


def _lte_quick_control_cards(basepath: str, model_relpath: str) -> list[dict[str, object]]:
    return _quick_control_cards(
        basepath,
        model_relpath,
        definitions_by_file=LTE_QUICK_CONTROLS,
        field_prefix="lte_value",
    )


def _result_quick_control_cards(basepath: str, model_relpath: str) -> list[dict[str, object]]:
    return _quick_control_cards(
        basepath,
        model_relpath,
        definitions_by_file=RESULT_QUICK_CONTROLS,
        field_prefix="result_value",
    )


def _validate_quick_values(
    filename: str,
    values: dict[str, object],
    *,
    definitions_by_file: dict[str, tuple[dict[str, str], ...]],
) -> dict[str, str]:
    definitions = definitions_by_file.get(filename)
    if definitions is None:
        raise ModelWorkflowError("Unsupported workflow quick-control file.")
    normalized: dict[str, str] = {}
    for definition in definitions:
        key = definition["key"]
        value = str(values.get(key, "")).strip()
        if not value or any(character in value for character in "\r\n[]!"):
            raise ModelWorkflowError(f"[{key}] requires a single control value.")
        kind = definition["kind"]
        if kind == "float":
            parsed = parse_float_token(value)
            if parsed is None or not (float("-inf") < parsed < float("inf")):
                raise ModelWorkflowError(f"[{key}] must be a finite number.")
        elif kind == "boolean":
            value = value.upper()
            if value not in {"T", "F"}:
                raise ModelWorkflowError(f"[{key}] must be T or F.")
        elif not value.isdigit():
            raise ModelWorkflowError(f"[{key}] must be an integer.")
        elif kind == "positive_integer" and int(value) <= 0:
            raise ModelWorkflowError(f"[{key}] must be greater than zero.")
        normalized[key] = value
    if "ND" in normalized and int(normalized["NP"]) != int(normalized["ND"]) + int(normalized["NC"]):
        raise ModelWorkflowError("[NP] must equal [ND] + [NC].")
    return normalized


def updated_control_contents(
    contents: str,
    filename: str,
    values: dict[str, str],
    *,
    definitions_by_file: dict[str, tuple[dict[str, str], ...]],
    marker_label: str,
) -> str:
    occurrences = _control_occurrences(contents)
    definitions = definitions_by_file[filename]
    for definition in definitions:
        key = definition["key"]
        if len(occurrences.get(key, [])) > 1:
            raise ModelWorkflowError(f"[{key}] occurs more than once; resolve it in the text editor.")

    lines = contents.splitlines(keepends=True)
    for definition in definitions:
        key = definition["key"]
        matches = occurrences.get(key, [])
        if matches:
            occurrence = matches[0]
            index = int(occurrence["line_index"])
            line = lines[index]
            lines[index] = (
                line[: int(occurrence["value_start"])]
                + values[key]
                + line[int(occurrence["value_end"]):]
            )
    updated = "".join(lines)
    missing = [definition for definition in definitions if not occurrences.get(definition["key"], [])]
    if missing:
        if updated and not updated.endswith(("\n", "\r")):
            updated += "\n"
        if updated and updated.strip():
            updated += f"! Added by CMFGEN Viewer {marker_label}\n"
        for definition in missing:
            key = definition["key"]
            updated += f"{values[key]:<12} [{key}] ! {definition['comment']}\n"
    return updated


def save_lte_quick_controls(
    basepath: str,
    *,
    model_relpath: str,
    filename: str,
    expected_digest: str,
    values: dict[str, object],
) -> dict[str, object]:
    return _save_workflow_quick_controls(
        basepath,
        model_relpath=model_relpath,
        filename=filename,
        expected_digest=expected_digest,
        values=values,
        definitions_by_file=LTE_QUICK_CONTROLS,
        marker_label="LTE quick setup",
    )


def save_result_quick_controls(
    basepath: str,
    *,
    model_relpath: str,
    filename: str,
    expected_digest: str,
    values: dict[str, object],
) -> dict[str, object]:
    return _save_workflow_quick_controls(
        basepath,
        model_relpath=model_relpath,
        filename=filename,
        expected_digest=expected_digest,
        values=values,
        definitions_by_file=RESULT_QUICK_CONTROLS,
        marker_label="LTE/hydro result review",
    )


def _save_workflow_quick_controls(
    basepath: str,
    *,
    model_relpath: str,
    filename: str,
    expected_digest: str,
    values: dict[str, object],
    definitions_by_file: dict[str, tuple[dict[str, str], ...]],
    marker_label: str,
) -> dict[str, object]:
    normalized_filename = str(filename).strip().upper()
    normalized_values = _validate_quick_values(
        normalized_filename,
        values,
        definitions_by_file=definitions_by_file,
    )
    lte_model_relpath = f"{model_relpath.rstrip('/')}/lte"
    try:
        record = load_model_parameter_file(
            basepath,
            model_relpath=lte_model_relpath,
            file_relpath=normalized_filename,
        )
        updated = updated_control_contents(
            str(record["contents"]),
            normalized_filename,
            normalized_values,
            definitions_by_file=definitions_by_file,
            marker_label=marker_label,
        )
        return save_model_parameter_edit(
            basepath,
            model_relpath=lte_model_relpath,
            file_relpath=normalized_filename,
            expected_digest=expected_digest,
            contents=updated,
        )
    except ModelEditorError as exc:
        raise ModelWorkflowError(str(exc)) from exc


def _promoted_radius_controls(model_dir: Path, lte_dir: Path) -> bool:
    generated, _ = rvsig_generated_values(lte_dir / HYDRO_OUTPUT)
    root = _control_numeric_values(model_dir / "VADAT")
    expected = {"RMAX": generated.get("radius_ratio")}
    if generated.get("core_radius") is not None:
        expected["RSTAR"] = generated["core_radius"]
    return all(value is not None and value > 0 and key in root
               and math.isclose(root[key], value, rel_tol=1e-10, abs_tol=1e-12)
               for key, value in expected.items())


def _promotion_vadat_warnings(model_dir: Path, lte_dir: Path) -> list[str]:
    root = _control_numeric_values(model_dir / "VADAT")
    lte = _control_numeric_values(lte_dir / "VADAT")
    differences = [f"{key}: root={root[key]:g}, LTE={lte[key]:g}"
                   for key in ("LSTAR", "TEFF", "LOGG", "MDOT", "VINF", "BETA", "MASS")
                   if key in root and key in lte and not math.isclose(root[key], lte[key], rel_tol=1e-8, abs_tol=0)]
    if not differences:
        return []
    return ["Root VADAT differs from the LTE/hydro configuration (" + "; ".join(differences) +
            "). Promotion preserves these root values and updates only generated radii. "
            "Review the differences and rerun LTE/hydro with aligned physics settings if needed."]


def inspect_lte_hydro_workflow(basepath: str, *, model_relpath: str, config: dict | None = None, template_root: str | None = None) -> dict[str, object]:
    normalized, model_dir = _resolve_model(basepath, model_relpath)
    # One process walk serves the activity check and both runtime panels of this status view.
    processes = snapshot_native_processes()
    activity = inspect_model_activity(model_dir, snapshot=processes)
    lte_dir = model_dir / "lte"
    root_files = [
        {**_file_state(model_dir / name), "required": name in ROOT_REQUIRED_INPUTS}
        for name in (*ROOT_REQUIRED_INPUTS, *ROOT_OPTIONAL_INPUTS)
    ]
    template_files = _preparation_templates(model_dir, template_root or (config or {}).get("template_root"))
    lte_files = [_file_state(lte_dir / name) for name in LTE_INPUTS]
    lte_exists = lte_dir.exists() or lte_dir.is_symlink()
    prepared = lte_dir.is_dir() and not lte_dir.is_symlink() and all(
        bool(item["exists"]) for item in lte_files
    )
    missing_root = [
        str(item["name"]) for item in root_files if item["required"] and not item["exists"]
    ]
    missing_templates = [str(item["name"]) for item in template_files if not item["exists"]]
    missing_lte = [str(item["name"]) for item in lte_files if not item["exists"]]
    prepare_allowed = not lte_exists and not missing_root and not missing_templates and activity["safe_to_modify"]
    if lte_exists and not prepared:
        prepare_reason = "The existing lte path is incomplete; repair or remove it manually before preparing again."
    elif missing_root:
        prepare_reason = f"Missing model input(s): {', '.join(missing_root)}."
    elif missing_templates:
        prepare_reason = f"Missing workflow template(s): {', '.join(missing_templates)}."
    elif prepared:
        prepare_reason = "The LTE workspace is prepared."
    else:
        prepare_reason = ""
    if not activity["safe_to_modify"]:
        prepare_reason = activity["reason"]

    lte_dependencies = tuple(lte_dir / name for name in ("VADAT", "MODEL_SPEC", "GRID_PARAMS"))
    lte_output = _file_state(lte_dir / LTE_OUTPUT, dependencies=lte_dependencies)
    hydro_dependencies = (lte_dir / LTE_OUTPUT, lte_dir / "HYDRO_PARAMS")
    hydro_output = _file_state(lte_dir / HYDRO_OUTPUT, dependencies=hydro_dependencies)
    missing_lte_controls = {
        "VADAT": _missing_control_keys(lte_dir / "VADAT", ("TEFF", "LOGG", "CHK_NG")),
        "MODEL_SPEC": _missing_control_keys(lte_dir / "MODEL_SPEC", ("ND", "NC", "NP")),
    }
    missing_lte_control_keys = [
        f"{filename} [{key}]"
        for filename, keys in missing_lte_controls.items()
        for key in keys
    ]
    lte_preflight = inspect_stage_preflight(model_dir, "lte", config=config, activity=activity)
    hydro_preflight = inspect_stage_preflight(model_dir, "hydro", config=config, activity=activity)
    lte_configured = bool(prepared and not missing_lte_control_keys)
    lte_ready = bool(lte_configured and not lte_preflight["blocking"])
    lte_runtime = inspect_workflow_runtime(lte_dir, "lte", snapshot=processes)
    hydro_runtime = inspect_workflow_runtime(lte_dir, "hydro", snapshot=processes)
    lte_ready = lte_ready and not lte_runtime["active"] and not hydro_runtime["active"]
    lte_diagnostics = inspect_lte_diagnostics(lte_dir, active=bool(lte_runtime["active"]))
    hydro_diagnostics = inspect_wind_hyd_diagnostics(
        lte_dir,
        active=bool(hydro_runtime["active"]),
    )
    lte_result_usable = bool(lte_output["fresh"] and not lte_diagnostics.get("fatal") and not lte_runtime["active"])
    lte_composition = preview_lte_hydro_alignment(model_dir)
    composition_ready = lte_composition["ready"] and not lte_composition["changed"]
    hydro_ready = bool(composition_ready and lte_configured and lte_result_usable and not hydro_preflight["blocking"] and not hydro_runtime["active"])
    hydro_output_ready = bool(
        composition_ready and lte_configured and activity["safe_to_modify"] and lte_result_usable
        and hydro_output["fresh"] and not hydro_diagnostics.get("fatal") and not hydro_runtime["active"]
    )
    promotion_ready = hydro_output_ready and _regular_file(model_dir / "VADAT")
    promoted = bool(
        promotion_ready
        and _same_contents(lte_dir / LTE_OUTPUT, model_dir / LTE_OUTPUT)
        and _same_contents(lte_dir / HYDRO_OUTPUT, model_dir / HYDRO_OUTPUT)
        and _same_contents(lte_dir / HYDRO_OUTPUT, model_dir / "RVSIG_COL")
        and _promoted_radius_controls(model_dir, lte_dir)
    )
    main_dependencies = tuple(model_dir / name for name in ("VADAT", "RVSIG_COL", LTE_OUTPUT))
    main_ready = activity["safe_to_modify"] and all(_regular_file(path) for path in main_dependencies)
    lte_command = external_stage_command(model_dir, "lte")
    hydro_command = external_stage_command(model_dir, "hydro")
    return {
        "model_relpath": normalized,
        "activity": activity,
        "lte_preflight": lte_preflight,
        "hydro_preflight": hydro_preflight,
        "model_path": str(model_dir),
        "lte_path": str(lte_dir),
        "lte_cleanup": inspect_lte_cleanup(lte_dir),
        "template_root": str(Path(template_root).expanduser().resolve()) if template_root is not None else None,
        "root_files": root_files,
        "template_files": template_files,
        "lte_files": lte_files,
        "missing_lte": missing_lte,
        "missing_lte_control_keys": missing_lte_control_keys,
        "lte_exists": lte_exists,
        "prepared": prepared,
        "prepare_allowed": prepare_allowed,
        "prepare_reason": prepare_reason,
        "rvsig_backup_exists": _regular_file(model_dir / "RVSIG_COL_OLD"),
        "lte_ready": lte_ready,
        "lte_output": lte_output,
        "lte_diagnostics": lte_diagnostics,
        "hydro_ready": hydro_ready,
        "hydro_output": hydro_output,
        "hydro_diagnostics": hydro_diagnostics,
        "hydro_output_ready": hydro_output_ready,
        "promotion_ready": promotion_ready,
        "promotion_vadat_warnings": _promotion_vadat_warnings(model_dir, lte_dir),
        "promoted": promoted,
        "main_ready": main_ready,
        "commands": {"lte": lte_command, "hydro": hydro_command},
        "hydro_answers": ["/null", "e", "70", "press Enter (or enter the required maximum optical depth)"],
        "lte_quick_control_cards": _lte_quick_control_cards(basepath, normalized) if prepared else [],
        "result_quick_control_cards": (
            _result_quick_control_cards(basepath, normalized) if prepared and hydro_output["exists"] else []
        ),
        "result_summary": _rvsig_result_summary(lte_dir),
        "lte_composition_alignment": lte_composition,
        "hydro_alignment": _hydro_parameter_alignment(basepath, normalized) if prepared else None,
        "lte_runtime": lte_runtime,
        "hydro_runtime": hydro_runtime,
    }


def _copy_regular(source: Path, destination: Path, *, writable=False) -> None:
    if not _regular_file(source):
        raise ModelWorkflowError(f"Required regular file is unavailable: {source}")
    (copy_working_file if writable else copy_readable)(source, destination)


def _initialize_hydro_parameters(staging: Path) -> dict[str, object]:
    """Initialize only new template copies; unsupported inputs remain unchanged."""
    try:
        records = {}
        for name in ("VADAT", "HYDRO_PARAMS"):
            payload = (staging / name).read_bytes()
            records[name] = {"contents": payload.decode("utf-8"),
                             "digest": hashlib.sha256(payload).hexdigest()}
    except UnicodeError:
        return {"initialized": False, "issues": ["VADAT or HYDRO_PARAMS is not valid UTF-8 text."]}
    preview = hydro_alignment_from_records(records)
    if not preview["ready"]:
        return {"initialized": False, "issues": preview["issues"]}
    values = preview["values"]
    updated = updated_control_contents(
        records["HYDRO_PARAMS"]["contents"], "HYDRO_PARAMS", values,
        definitions_by_file={"HYDRO_PARAMS": tuple({"key": key, "comment": "Initialized from VADAT"} for key in values)},
        marker_label="workspace initialization",
    )
    updated += ("\n! CMFGEN Viewer: initialized from LTE/VADAT during workspace preparation.\n"
                "! CON_R preserves the template CON_R / REF_R ratio; review before running hydro.\n")
    target = staging / "HYDRO_PARAMS"
    _atomic_write(target, updated.encode("utf-8"), stat.S_IMODE(target.stat().st_mode))
    return {"initialized": True, "issues": []}


def prepare_lte_hydro_workspace(basepath: str, *, model_relpath: str, template_root: str | None = None, expected_digests: dict[str, str | None] | None = None) -> dict[str, object]:
    with MODEL_WRITE_LOCK, model_mutation_guard(_resolve_model(basepath, model_relpath)[1], ModelWorkflowError):
        state = inspect_lte_hydro_workflow(basepath, model_relpath=model_relpath, template_root=template_root)
        if not state["prepare_allowed"]:
            raise ModelWorkflowError(str(state["prepare_reason"] or "LTE workspace cannot be prepared."))
        model_dir = Path(str(state["model_path"]))
        lte_dir = model_dir / "lte"
        templates = state["template_files"]
        if expected_digests is not None and any(
            item["exists"] and item["path"] not in expected_digests
            for item in templates
        ):
            raise ModelWorkflowError("Template selection changed since preflight; rebuild the plan.")
        for path, expected in (expected_digests or {}).items():
            source = Path(path)
            current = hashlib.sha256(source.read_bytes()).hexdigest() if source.exists() else None
            if current != expected:
                raise ModelWorkflowError(f"Input changed since preflight: {path}")
        staging = Path(tempfile.mkdtemp(prefix=".cmfgen-lte-", dir=str(model_dir)))
        created_rvsig_backup = False
        try:
            for name in ROOT_REQUIRED_INPUTS:
                _copy_regular(model_dir / name, staging / name, writable=True)
            for item in templates:
                if not item["exists"]:
                    raise ModelWorkflowError(f"Required workflow template is unavailable: {item['name']}")
                _copy_regular(Path(item["path"]), staging / item["name"], writable=True)
            hydro_initialization = _initialize_hydro_parameters(staging)
            if _regular_file(model_dir / "RVSIG_COL") and not (model_dir / "RVSIG_COL_OLD").exists():
                _copy_regular(model_dir / "RVSIG_COL", model_dir / "RVSIG_COL_OLD")
                created_rvsig_backup = True
            staging.chmod(0o755)
            os.replace(staging, lte_dir)
        except (OSError, shutil.Error) as exc:
            if created_rvsig_backup:
                try:
                    (model_dir / "RVSIG_COL_OLD").unlink()
                except OSError:
                    pass
            raise ModelWorkflowError(f"Could not prepare LTE workspace: {exc}") from exc
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
    prepared = inspect_lte_hydro_workflow(basepath, model_relpath=model_relpath, template_root=template_root)
    prepared["hydro_initialized"] = hydro_initialization["initialized"]
    prepared["hydro_initialization_issues"] = hydro_initialization["issues"]
    return prepared


def _atomic_copy(source: Path, destination: Path, *, writable=False) -> None:
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=".cmfgen-promote-", dir=str(destination.parent))
        temporary = Path(name)
        with source.open("rb") as source_handle, os.fdopen(descriptor, "wb") as target_handle:
            shutil.copyfileobj(source_handle, target_handle)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        source_mode = stat.S_IMODE(source.stat().st_mode)
        temporary.chmod(readable_mode(source_mode) | (stat.S_IWUSR if writable else 0))
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def _atomic_write(destination: Path, contents: bytes, mode: int) -> None:
    temporary: Path | None = None
    try:
        descriptor, name = tempfile.mkstemp(prefix=".cmfgen-promote-", dir=str(destination.parent))
        temporary = Path(name)
        with os.fdopen(descriptor, "wb") as target_handle:
            target_handle.write(contents)
            target_handle.flush()
            os.fsync(target_handle.fileno())
        temporary.chmod(readable_mode(mode))
        os.replace(temporary, destination)
        temporary = None
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                pass


def cleanup_lte_workspace(
    basepath: str, *, model_relpath: str, expected_entries=None,
) -> dict:
    model_dir = _resolve_model(basepath, model_relpath)[1]
    with MODEL_WRITE_LOCK, model_mutation_guard(model_dir, ModelWorkflowError):
        archive_root = model_dir / MODEL_EDITOR_BACKUP_DIR
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        archive_dir = archive_root / "lte-cleanup" / timestamp
        try:
            mkdir_readable(archive_root, exist_ok=True)
            result = archive_lte_temporaries(model_dir / "lte", archive_dir, expected_entries=expected_entries)
            result["recovery"] = compact_recovery(archive_dir)
            return result
        except (OSError, LteCleanupError) as exc:
            raise ModelWorkflowError(f"Could not clean LTE temporary files: {exc}") from exc


def promote_lte_hydro_results(
    basepath: str, *, model_relpath: str, expected_cleanup_entries=None,
) -> dict[str, object]:
    with MODEL_WRITE_LOCK, model_mutation_guard(_resolve_model(basepath, model_relpath)[1], ModelWorkflowError):
        state = inspect_lte_hydro_workflow(basepath, model_relpath=model_relpath)
        if not state["promotion_ready"]:
            composition = state["lte_composition_alignment"]
            if composition["ready"] and composition["changed"]:
                raise ModelWorkflowError("Apply LTE parameters to align MU_ATOM, then rerun hydro before promotion.")
            raise ModelWorkflowError(
                "Fresh ROSSELAND_LTE_TAB and RVSIG_COL_NEW outputs are required before promotion."
            )
        model_dir = Path(str(state["model_path"]))
        lte_dir = model_dir / "lte"
        lte_vadat = lte_dir / "VADAT"
        try:
            validate_lte_cleanup(lte_dir, expected_cleanup_entries)
        except LteCleanupError as exc:
            raise ModelWorkflowError(str(exc)) from exc
        generated, _metadata = rvsig_generated_values(lte_dir / HYDRO_OUTPUT)
        generated_rmax = generated.get("radius_ratio")
        if generated_rmax is None or generated_rmax <= 0:
            raise ModelWorkflowError(
                "RVSIG_COL_NEW does not report a valid inner-to-outer radius ratio."
            )
        try:
            lte_vadat_contents = lte_vadat.read_text(encoding="utf-8", errors="strict")
            lte_vadat_info = lte_vadat.stat()
        except (OSError, UnicodeError) as exc:
            raise ModelWorkflowError(f"Could not read lte/VADAT before promotion: {exc}") from exc
        root_vadat = model_dir / "VADAT"
        if root_vadat.is_symlink() or not _regular_file(root_vadat):
            raise ModelWorkflowError("A regular current root VADAT is required for promotion")
        try:
            root_vadat_contents = root_vadat.read_bytes().decode("utf-8", errors="strict")
            root_vadat_info = root_vadat.stat()
        except (OSError, UnicodeError) as exc:
            raise ModelWorkflowError(f"Could not read root VADAT before promotion: {exc}") from exc
        radius_values = {"RMAX": f"{generated_rmax:.12g}"}
        generated_rstar = generated.get("core_radius")
        if generated_rstar is not None:
            if generated_rstar <= 0:
                raise ModelWorkflowError("RVSIG_COL_NEW reports an invalid core radius.")
            radius_values["RSTAR"] = f"{generated_rstar:.12g}"
        synchronized_vadat = updated_control_contents(
            lte_vadat_contents,
            "VADAT",
            radius_values,
            definitions_by_file={"VADAT": tuple({"key": key, "comment": "Radius from the generated hydro structure"} for key in radius_values)},
            marker_label="hydro result promotion",
        ).encode("utf-8")
        synchronized_root_vadat = updated_control_contents(
            root_vadat_contents, "VADAT", radius_values,
            definitions_by_file={"VADAT": tuple({"key": key, "comment": "Radius from the generated hydro structure"} for key in radius_values)},
            marker_label="hydro result promotion",
        ).encode("utf-8")
        sources = {
            "ROSSELAND_LTE_TAB": lte_dir / "ROSSELAND_LTE_TAB",
            "RVSIG_COL_NEW": lte_dir / "RVSIG_COL_NEW",
            "RVSIG_COL": lte_dir / "RVSIG_COL_NEW",
        }
        promoted_targets = (*sources, "VADAT")
        for name in (*promoted_targets, *MAIN_STATE_FILES):
            if (model_dir / name).is_symlink():
                raise ModelWorkflowError(f"Refusing to modify symlinked model target: {name}")
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S.%fZ")
        backup_dir = model_dir / MODEL_EDITOR_BACKUP_DIR / "lte-hydro" / timestamp
        original_names: set[str] = set()
        replaced_names: list[str] = []
        invalidated_names: list[str] = []
        cleanup = {"removed_files": []}
        cleanup_archive = backup_dir / "lte" / "temporary"
        try:
            mkdir_readable(model_dir / MODEL_EDITOR_BACKUP_DIR, exist_ok=True)
            mkdir_readable(backup_dir, parents=True, exist_ok=False)
            mkdir_readable(backup_dir / "lte")
            copy_readable(lte_vadat, backup_dir / "lte" / "VADAT")
            for name in promoted_targets:
                target = model_dir / name
                if _regular_file(target):
                    original_names.add(name)
                    copy_readable(target, backup_dir / name)
            for name in MAIN_STATE_FILES:
                target = model_dir / name
                if target.exists() and not _regular_file(target):
                    raise ModelWorkflowError(f"Refusing to invalidate non-regular model target: {name}")
                if _regular_file(target):
                    copy_readable(target, backup_dir / name)
            _atomic_write(
                lte_vadat,
                synchronized_vadat,
                stat.S_IMODE(lte_vadat_info.st_mode),
            )
            os.utime(
                lte_vadat,
                ns=(lte_vadat_info.st_atime_ns, lte_vadat_info.st_mtime_ns),
            )
            for name, source in sources.items():
                _atomic_copy(source, model_dir / name, writable=True)
                replaced_names.append(name)
            _atomic_write(root_vadat, synchronized_root_vadat, stat.S_IMODE(root_vadat_info.st_mode))
            replaced_names.append("VADAT")
            for name in MAIN_STATE_FILES:
                target = model_dir / name
                if _regular_file(target):
                    target.unlink()
                    invalidated_names.append(name)
            cleanup = archive_lte_temporaries(
                lte_dir, cleanup_archive, expected_entries=expected_cleanup_entries,
            )
            backup_relpath = backup_dir.relative_to(model_dir).as_posix()
            mark_model_inputs_modified(
                model_dir,
                file_relpath="LTE/hydro promoted outputs",
                backup_relpath=backup_relpath,
            )
        except (OSError, shutil.Error, ModelEditorError, ModelWorkflowError, LteCleanupError) as exc:
            restore_lte_temporaries(lte_dir, cleanup_archive, cleanup["removed_files"])
            for name in reversed(replaced_names):
                target = model_dir / name
                try:
                    if name in original_names:
                        _atomic_copy(backup_dir / name, target)
                    else:
                        target.unlink(missing_ok=True)
                except OSError:
                    pass
            for name in invalidated_names:
                try:
                    _atomic_copy(backup_dir / name, model_dir / name)
                except OSError:
                    pass
            try:
                _atomic_copy(backup_dir / "lte" / "VADAT", lte_vadat)
                os.utime(
                    lte_vadat,
                    ns=(lte_vadat_info.st_atime_ns, lte_vadat_info.st_mtime_ns),
                )
            except OSError:
                pass
            raise ModelWorkflowError(f"Could not promote LTE/hydro results: {exc}") from exc
    recovery = compact_recovery(backup_dir)
    result = inspect_lte_hydro_workflow(basepath, model_relpath=model_relpath)
    result["recovery"] = recovery
    result["backup_relpath"] = backup_relpath
    result["lte_cleanup_result"] = cleanup
    result["invalidated_files"] = invalidated_names
    result["synchronized_rmax"] = generated_rmax
    result["synchronized_rstar"] = generated_rstar
    return result
