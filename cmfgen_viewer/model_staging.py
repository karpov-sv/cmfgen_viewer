"""Guarded filesystem operations for creating, moving, and cleaning CMFGEN models."""

from __future__ import annotations

from fnmatch import fnmatchcase
import os
from pathlib import Path
import shutil
import tempfile
from threading import Lock

from .core.workflow_permissions import copy_readable, make_readable, mkdir_readable, readable_mode
from .core.paths import resolve_path
from .model_detection import is_model_directory
from .model_activity import model_mutation_guard, model_read_guard
from .model_templates import resolve_model_template


MODEL_CREATE_REQUIRED_FILES = ("IN_ITS", "VADAT", "MODEL_SPEC", "GAMMAS")
MODEL_CREATE_OPTIONAL_FILES = (
    "batch.sh",
    "atomic_links.json",
    "batch_ins.sh",
    "clean.sh",
    "RVSIG_COL",
    ".cmfgen-structure-update.json",
    "HYDRO_DEFAULTS",
    "ROSSELAND_LTE_TAB",
    "RDINR",
    "ADJUST_R_DEFAULTS",
    "IT_SPECIFIER",
    "arnaud_rothenflug.dat",
)
MODEL_CREATE_OBSERVER_REQUIRED_FILES = (
    "CMF_FLUX_PARAM_INIT",
)
MODEL_CREATE_OBSERVER_OPTIONAL_FILES = (
    "batobs.sh",
    "bat_ins.sh",
    "IN_FILE",
    "CFDAT_IN",
    "TWO_PHOT_DATA",
    "MODEL_SPEC",
    "rmlinks_local",
)
MODEL_CREATE_SN_MARKERS = {
    "SN_HYDRO_DATA",
    "SN_HYDRO_FOR_NEXT_MODEL",
    "JH_AT_CURRENT_TIME",
    "JH_AT_OLD_TIME",
    "CUR_MODEL_DATA",
    "OLD_MODEL_DATA",
    "NUC_DECAY_DATA",
}
# Active deletions in cur_cmf/com/clean.sh. EDDFACTOR and EDDFACTOR_INFO are
# intentionally absent because their commands are commented out in that canonical script.
MODEL_CLEANUP_FILES = {
    "BAION": "Matrix workspace",
    "BAMAT": "Matrix workspace",
    "BAIONPNT": "Matrix workspace",
    "BAMATPNT": "Matrix workspace",
    "BA_STEQ": "Matrix workspace",
    "J_COMP": "Diagnostic output",
    "JEW": "Diagnostic output",
    "EWDATA": "Diagnostic output",
    "STEQ_VALS": "Diagnostic output",
    "LINEHEAT": "Diagnostic output",
    "NETRATE": "Diagnostic output",
    "TOTRATE": "Diagnostic output",
    "TRANS_INFO": "Diagnostic output",
    "CFDAT_OUT": "Diagnostic output",
    "CONT_FREQ": "Diagnostic output",
    "fort.63": "Fortran scratch unit",
    "fort.88": "Fortran scratch unit",
    "fort.53": "Fortran scratch unit",
}
MODEL_CLEANUP_PATTERNS = (
    ("BA_ASCI_N_D*", "Matrix workspace"),
    ("*SCRATCH*", "Scratch file"),
)
MODEL_WRITE_LOCK = Lock()


class ModelStagingError(ValueError):
    """Raised when a model cannot be staged safely or completely."""


def human_size(size: int) -> str:
    value = float(max(0, size))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024.0 or unit == "TB":
            return f"{int(value)} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024.0
    return f"{size} B"


def is_sn_model_directory(model_dir: Path) -> bool:
    try:
        names = {entry.name.upper() for entry in model_dir.iterdir()}
    except OSError:
        return False
    return bool(names & MODEL_CREATE_SN_MARKERS)


def _normalize_relpath(raw_path: str, *, label: str) -> str:
    text = str(raw_path).strip()
    rel = Path(text)
    if not text or text in {".", "/"}:
        raise ModelStagingError(f"{label} is required.")
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        raise ModelStagingError(f"{label} must be a relative path without '..' components.")
    parts = [part for part in rel.parts if part not in {"", "."}]
    if not parts:
        raise ModelStagingError(f"{label} is required.")
    return Path(*parts).as_posix()


def _model_source(basepath: str, source_relpath: str) -> tuple[str, Path]:
    normalized = _normalize_relpath(source_relpath, label="Source model path")
    try:
        source = resolve_path(basepath, normalized)
    except FileNotFoundError as exc:
        raise ModelStagingError("Source model directory was not found.") from exc
    if not is_model_directory(source):
        raise ModelStagingError("Source path is not a recognized CMFGEN model directory.")
    if is_sn_model_directory(source):
        raise ModelStagingError("Creating a model from an SN solution is not supported yet.")
    return normalized, source


def _model_destination(
    basepath: str,
    *,
    source_relpath: str,
    destination_relpath: str,
) -> tuple[str, Path]:
    normalized = _normalize_relpath(destination_relpath, label="Destination model path")
    source_parts = Path(source_relpath).parts
    destination_parts = Path(normalized).parts
    if destination_parts == source_parts:
        raise ModelStagingError("Destination must differ from the source model.")
    if destination_parts[: len(source_parts)] == source_parts:
        raise ModelStagingError("Destination cannot be inside the source model directory.")

    destination = Path(basepath).expanduser().resolve().joinpath(*destination_parts)
    if destination.exists() or destination.is_symlink():
        raise ModelStagingError("Destination already exists; existing directories are never merged or overwritten.")
    if not destination.parent.is_dir():
        raise ModelStagingError("Destination parent directory does not exist.")
    return normalized, destination


def _copy_entry(
    source: Path,
    *,
    destination_name: str,
    category: str,
    source_name: str | None = None,
) -> dict[str, object]:
    try:
        file_stat = source.stat()
    except OSError as exc:
        raise ModelStagingError(f"Could not inspect required source file '{source.name}': {exc}") from exc
    if not source.is_file():
        raise ModelStagingError(f"Source entry '{source.name}' is not a regular file.")
    source_label = source_name or source.name
    return {
        "source_name": source_label,
        "source_path": str(source),
        "destination_name": destination_name,
        "category": category,
        "size": int(file_stat.st_size),
        "human_size": human_size(int(file_stat.st_size)),
        "renamed": Path(source_label).name != Path(destination_name).name,
    }


def plan_model_from_solution(
    basepath: str,
    *,
    source_relpath: str,
    destination_relpath: str,
    template_root: str | None = None,
) -> dict[str, object]:
    source_relpath, source = _model_source(basepath, source_relpath)
    destination_relpath, destination = _model_destination(
        basepath,
        source_relpath=source_relpath,
        destination_relpath=destination_relpath,
    )

    entries: list[dict[str, object]] = []
    missing_required: list[str] = []
    warnings: list[str] = []
    destination_names: set[str] = set()

    reusable = {"batch.sh", "batch_ins.sh", "clean.sh", "IN_ITS",
                "HYDRO_DEFAULTS", "ADJUST_R_DEFAULTS", "IT_SPECIFIER", "obs/clean.sh"}
    reusable.update(f"obs/{name}" for name in (
        *MODEL_CREATE_OBSERVER_REQUIRED_FILES, *MODEL_CREATE_OBSERVER_OPTIONAL_FILES,
    ) if name != "MODEL_SPEC")

    def setup_file(relative: str) -> tuple[Path | None, str]:
        path = source / relative
        if path.is_file():
            return path, "source model"
        if relative in reusable:
            resolved = resolve_model_template(source, relative, template_root=template_root)
            if resolved["exists"]:
                return Path(resolved["path"]), resolved["origin"]
        return None, ""

    def setup_entry(path: Path, relative: str, destination: str, category: str, origin: str):
        return {**_copy_entry(path, source_name=relative, destination_name=destination,
                             category=category), "origin": origin}

    for name in MODEL_CREATE_REQUIRED_FILES:
        source_file, origin = setup_file(name)
        if source_file is None:
            missing_required.append(name)
            continue
        destination_name = "GAMMAS_IN" if name == "GAMMAS" else name
        entry = setup_entry(source_file, name, destination_name, "Required", origin)
        entries.append(entry)
        destination_names.add(destination_name)

    try:
        output_files = sorted(
            (entry for entry in source.iterdir() if entry.name.endswith("OUT") and entry.is_file()),
            key=lambda entry: entry.name.lower(),
        )
    except OSError as exc:
        raise ModelStagingError(f"Could not list source model files: {exc}") from exc
    if not output_files:
        missing_required.append("*OUT")
    for source_file in output_files:
        destination_name = f"{source_file.name[:-3]}_IN"
        if destination_name in destination_names:
            raise ModelStagingError(f"Multiple source files would create '{destination_name}'.")
        entries.append(
            _copy_entry(source_file, destination_name=destination_name, category="Solution output → input")
        )
        destination_names.add(destination_name)

    for name in MODEL_CREATE_OPTIONAL_FILES:
        source_file, origin = setup_file(name)
        if source_file is None:
            continue
        if name in destination_names:
            raise ModelStagingError(f"Multiple source files would create '{name}'.")
        entries.append(setup_entry(source_file, name, name, "Optional support", origin))
        destination_names.add(name)

    observer_dir = source / "obs"
    observer_files = {
        name: setup_file(f"obs/{name}")
        for name in (*MODEL_CREATE_OBSERVER_REQUIRED_FILES, *MODEL_CREATE_OBSERVER_OPTIONAL_FILES)
    }
    observer_setup = observer_dir.is_dir() or any(
        observer_files[name][0] is not None for name in MODEL_CREATE_OBSERVER_REQUIRED_FILES
    )
    if observer_setup:
        for name, (source_file, origin) in observer_files.items():
            if source_file is None:
                if name in MODEL_CREATE_OBSERVER_REQUIRED_FILES:
                    warnings.append(f"Observer setup is missing obs/{name}.")
                continue
            entries.append(setup_entry(source_file, f"obs/{name}", f"obs/{name}",
                                       "Observer setup", origin))
        observer_clean, origin = setup_file("obs/clean.sh")
        relative = "obs/clean.sh"
        if observer_clean is None:
            observer_clean, origin = setup_file("clean.sh")
            relative = "clean.sh"
        if observer_clean is not None:
            entries.append(setup_entry(observer_clean, relative, "obs/clean.sh",
                                       "Observer setup", origin))
        else:
            warnings.append("Observer setup has no clean.sh in obs/ or the model root.")
    else:
        warnings.append("Source model has no obs/ directory or observer templates; observer-run setup will not be created.")

    category_order = {
        "Required": 0,
        "Solution output → input": 1,
        "Optional support": 2,
        "Observer setup": 3,
    }
    entries.sort(
        key=lambda item: (
            category_order.get(str(item["category"]), 99),
            str(item["destination_name"]).lower(),
        )
    )
    total_size = sum(int(item["size"]) for item in entries)
    return {
        "source_relpath": source_relpath,
        "source_path": str(source),
        "destination_relpath": destination_relpath,
        "destination_path": str(destination),
        "resolved_destination_path": str(destination.resolve()),
        "entries": entries,
        "entry_count": len(entries),
        "total_size": total_size,
        "human_size": human_size(total_size),
        "missing_required": missing_required,
        "warnings": warnings,
        "observer_setup": observer_setup,
        "ready": not missing_required,
    }


def _copy_source_snapshot(plan):
    result = {}
    for entry in plan['entries']:
        path = Path(entry['source_path'])
        info = path.stat()
        result[str(path)] = (str(path.resolve()), info.st_dev, info.st_ino, info.st_size,
                             info.st_mtime_ns, info.st_ctime_ns)
    return result


def create_model_from_solution(
    basepath: str,
    *,
    source_relpath: str,
    destination_relpath: str,
    template_root: str | None = None,
) -> dict[str, object]:
    with MODEL_WRITE_LOCK:
        staging_path: Path | None = None
        try:
            with model_read_guard(_model_source(basepath, source_relpath)[1], ModelStagingError):
                plan = plan_model_from_solution(
                    basepath,
                    source_relpath=source_relpath,
                    destination_relpath=destination_relpath,
                    template_root=template_root,
                )
                missing = plan.get("missing_required")
                if isinstance(missing, list) and missing:
                    raise ModelStagingError(f"Source model is missing required files: {', '.join(map(str, missing))}.")

                source = Path(str(plan["source_path"]))
                destination = Path(str(plan["destination_path"]))
                source_snapshot = _copy_source_snapshot(plan)
                staging_path = Path(tempfile.mkdtemp(prefix=".cmfgen-create-", dir=str(destination.parent)))
                staging_path.chmod(readable_mode(source.stat().st_mode, directory=True) | 0o700)
                entries = plan.get("entries")
                if not isinstance(entries, list):
                    raise ModelStagingError("Model copy plan is invalid.")
                if bool(plan.get("observer_setup", False)):
                    observer_source = source / "obs"
                    observer_destination = staging_path / "obs"
                    mkdir_readable(observer_destination)
                    mode = readable_mode(observer_source.stat().st_mode, directory=True) if observer_source.is_dir() else 0o755
                    observer_destination.chmod(mode | 0o700)
                for entry in entries:
                    if not isinstance(entry, dict):
                        raise ModelStagingError("Model copy plan contains an invalid entry.")
                    source_file = Path(str(entry["source_path"]))
                    destination_file = staging_path.joinpath(*Path(str(entry["destination_name"])).parts)
                    mkdir_readable(destination_file.parent, parents=True, exist_ok=True)
                    copy_readable(source_file, destination_file, follow_symlinks=True)
                    destination_file.chmod(destination_file.stat().st_mode | 0o200)

                current = plan_model_from_solution(basepath, source_relpath=source_relpath,
                    destination_relpath=destination_relpath, template_root=template_root)
                if current != plan or _copy_source_snapshot(plan) != source_snapshot:
                    raise ModelStagingError('Source model changed while being copied; retry after it settles.')
            # Finish source validation and release any shared source lock before
            # publishing. No partially verified copy is visible at destination.
            if destination.exists() or destination.is_symlink():
                raise ModelStagingError(
                    "Destination appeared while the model was being copied; nothing was overwritten."
                )
            os.rename(staging_path, destination)
            staging_path = None
        except ModelStagingError:
            raise
        except OSError as exc:
            raise ModelStagingError(f"Could not create model: {exc}") from exc
        finally:
            if staging_path is not None and staging_path.exists():
                shutil.rmtree(staging_path)
        return plan


def rename_model_directory(
    basepath: str,
    *,
    source_relpath: str,
    destination_relpath: str,
) -> dict[str, str]:
    """Atomically rename or move a model directory within the configured root."""
    normalized_source = _normalize_relpath(source_relpath, label="Source model path")

    with MODEL_WRITE_LOCK, model_mutation_guard(_cleanup_model_source(basepath, normalized_source)[1], ModelStagingError):
        try:
            source = resolve_path(basepath, normalized_source)
        except FileNotFoundError as exc:
            raise ModelStagingError("Source model directory was not found.") from exc
        if not is_model_directory(source):
            raise ModelStagingError("Source path is not a recognized CMFGEN model directory.")
        destination_relpath, destination = _model_destination(
            basepath,
            source_relpath=normalized_source,
            destination_relpath=destination_relpath,
        )
        try:
            shutil.move(str(source), str(destination))
        except (OSError, shutil.Error) as exc:
            raise ModelStagingError(f"Could not rename or move model: {exc}") from exc

    return {
        "source_relpath": normalized_source,
        "source_path": str(source),
        "destination_relpath": destination_relpath,
        "destination_path": str(destination),
        "resolved_destination_path": str(destination.resolve()),
        "model_name": destination.name,
    }


def _cleanup_model_source(basepath: str, model_relpath: str) -> tuple[str, Path]:
    normalized = _normalize_relpath(model_relpath, label="Model path")
    try:
        model_dir = resolve_path(basepath, normalized)
    except FileNotFoundError as exc:
        raise ModelStagingError("Model directory was not found.") from exc
    if not is_model_directory(model_dir):
        raise ModelStagingError("Path is not a recognized CMFGEN model directory.")
    return normalized, model_dir


def _cleanup_reason(name: str, *, is_symlink: bool) -> str | None:
    if is_symlink:
        return "Top-level symlink (clean.sh rmlinks)"
    reason = MODEL_CLEANUP_FILES.get(name)
    if reason:
        return reason
    for pattern, pattern_reason in MODEL_CLEANUP_PATTERNS:
        if fnmatchcase(name, pattern):
            return pattern_reason
    return None


def build_cleanup_plan(model_relpath: str, model_dir: Path) -> dict[str, object]:
    entries: list[dict[str, object]] = []
    try:
        children = list(model_dir.iterdir())
    except OSError as exc:
        raise ModelStagingError(f"Could not list model directory: {exc}") from exc

    for child in children:
        try:
            is_symlink = child.is_symlink()
            if not is_symlink and not child.is_file():
                continue
            reason = _cleanup_reason(child.name, is_symlink=is_symlink)
            if reason is None:
                continue
            info = child.lstat()
            size = int(info.st_size)
            target = os.readlink(child) if is_symlink else ""
        except OSError as exc:
            raise ModelStagingError(f"Could not inspect cleanup candidate '{child.name}': {exc}") from exc
        entries.append(
            {
                "name": child.name,
                "path": str(child),
                "kind": "Symlink" if is_symlink else "File",
                "reason": reason,
                "target": target,
                "size": size,
                "human_size": human_size(size),
                "modified_ns": int(info.st_mtime_ns),
                "changed_ns": int(info.st_ctime_ns),
            }
        )

    entries.sort(key=lambda item: str(item["name"]).lower())
    total_size = sum(int(item["size"]) for item in entries)
    return {
        "model_relpath": model_relpath,
        "model_path": str(model_dir),
        "entries": entries,
        "entry_count": len(entries),
        "total_size": total_size,
        "human_size": human_size(total_size),
    }


def plan_model_cleanup(basepath: str, *, model_relpath: str) -> dict[str, object]:
    normalized, model_dir = _cleanup_model_source(basepath, model_relpath)
    return _build_model_cleanup_plan(normalized, model_dir)


def _build_model_cleanup_plan(model_relpath: str, model_dir: Path) -> dict[str, object]:
    # Imported here because the LTE policy shares the main cleanup constants.
    from .lte_cleanup import inspect_lte_cleanup

    plan = build_cleanup_plan(model_relpath, model_dir)
    entries = plan["entries"]
    for workspace in ("lte", "obs"):
        folder = model_dir / workspace
        if folder.is_symlink() or not folder.is_dir():
            continue
        cleanup = (inspect_lte_cleanup(folder) if workspace == "lte"
                   else build_cleanup_plan(workspace, folder))
        for item in cleanup["entries"]:
            entries.append({**item, "name": f"{workspace}/{item['name']}",
                            "path": str(folder / item["name"])})
    entries.sort(key=lambda item: str(item["name"]).lower())
    total_size = sum(int(item["size"]) for item in entries)
    return {**plan, "entries": entries, "entry_count": len(entries),
            "total_size": total_size, "human_size": human_size(total_size)}


def cleanup_model_directory(
    basepath: str,
    *,
    model_relpath: str,
    selected_names: list[str],
    expected_entries: list[dict[str, object]] | None = None,
    archive_dir: Path | None = None,
) -> dict[str, object]:
    requested: list[str] = []
    seen: set[str] = set()
    for raw_name in selected_names:
        name = str(raw_name)
        name_path = Path(name)
        if (not name or name_path.is_absolute() or ".." in name_path.parts
                or name_path.as_posix() != name or name == "."
                or not (len(name_path.parts) == 1 or (
                    len(name_path.parts) == 2 and name_path.parts[0] in {"lte", "obs"}))):
            raise ModelStagingError("Cleanup selection contains an invalid file name.")
        if name not in seen:
            requested.append(name)
            seen.add(name)
    if not requested:
        raise ModelStagingError("Select at least one cleanup candidate.")

    with MODEL_WRITE_LOCK, model_mutation_guard(_cleanup_model_source(basepath, model_relpath)[1], ModelStagingError):
        normalized, model_dir = _cleanup_model_source(basepath, model_relpath)
        plan = _build_model_cleanup_plan(normalized, model_dir)
        candidates = {str(item["name"]): item for item in plan["entries"] if isinstance(item, dict)}
        if expected_entries is not None:
            expected = {
                str(item.get("name", "")): item
                for item in expected_entries
                if isinstance(item, dict)
            }
            signature_keys = ("name", "kind", "target", "size", "modified_ns", "changed_ns")
            for name in requested:
                before = expected.get(name)
                current = candidates.get(name)
                if before is None or current is None or any(
                    before.get(key) != current.get(key) for key in signature_keys
                ):
                    raise ModelStagingError(
                        f"Cleanup candidate changed since preflight: {name}"
                    )
        resolved_archive: Path | None = None
        if archive_dir is not None:
            archive_is_symlink = archive_dir.is_symlink()
            resolved_archive = archive_dir.resolve()
            if (
                not resolved_archive.is_dir()
                or archive_is_symlink
                or not resolved_archive.is_relative_to(model_dir)
            ):
                raise ModelStagingError(
                    "Cleanup archive must be an existing regular directory inside the model."
                )
        removed: list[dict[str, object]] = []
        skipped: list[str] = []
        failures: list[dict[str, str]] = []
        for name in requested:
            candidate = candidates.get(name)
            if candidate is None:
                skipped.append(name)
                continue
            try:
                source = model_dir / name
                if source.parent != model_dir and source.parent.is_symlink():
                    raise ModelStagingError("Cleanup workspace changed into a symbolic link.")
                if resolved_archive is None:
                    source.unlink()
                else:
                    destination = resolved_archive / name
                    if destination.exists() or destination.is_symlink():
                        raise FileExistsError(f"Cleanup archive target already exists: {destination}")
                    mkdir_readable(destination.parent, parents=True, exist_ok=True)
                    os.replace(source, destination)
                    make_readable(destination)
            except OSError as exc:
                failures.append({"name": name, "error": str(exc)})
            else:
                removed.append(candidate)

    return {
        "model_relpath": normalized,
        "model_path": str(model_dir),
        "removed": removed,
        "removed_count": len(removed),
        "skipped": skipped,
        "skipped_count": len(skipped),
        "failures": failures,
        "failed_count": len(failures),
    }
