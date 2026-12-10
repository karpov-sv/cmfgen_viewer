"""Recognize CMFGEN model directories from their marker files and folder names."""

from __future__ import annotations

from pathlib import Path

# MODEL_SPEC identifies the run configuration, while one of these files confirms
# that the directory is a concrete CMFGEN run rather than a generic input folder.
MODEL_PRIMARY_MARKERS = {"MODEL_SPEC"}
MODEL_SECONDARY_MARKERS = {"VADAT", "RVTJ", "MODEL", "IN_ITS"}


def is_model_directory(path: str | Path) -> bool:
    """Return whether *path* itself contains the markers for a CMFGEN model."""
    directory = Path(path).expanduser()
    if not directory.is_dir():
        return False
    try:
        names = {entry.name.upper() for entry in directory.iterdir()}
    except OSError:
        return False
    return MODEL_PRIMARY_MARKERS <= names and bool(MODEL_SECONDARY_MARKERS & names)


def is_model_context_path(relpath: str) -> bool:
    """
    Return True when the path is in a concrete model folder.

    Keep supporting the conventional ``model*`` directory names, but also detect
    existing CMFGEN run directories from their characteristic files.  The latter
    supports run IDs such as ``CMF1770005901JULIKAS3`` and their subdirectories.
    """
    parts = [part.lower() for part in Path(relpath).parts if part not in ("", ".")]
    for part in parts:
        if part.startswith("model") and part != "models":
            return True

    path = Path(relpath).expanduser()
    if not path.exists():
        return False
    if path.is_file():
        path = path.parent

    for directory in (path, *path.parents):
        if is_model_directory(directory):
            return True
    return False
