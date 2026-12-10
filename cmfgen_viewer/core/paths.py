"""Safe resolution of URL-supplied paths below a configured root."""

from __future__ import annotations

from pathlib import Path


def resolve_path(basepath: str, relpath: str = "") -> Path:
    base = Path(basepath).expanduser().resolve()
    rel = Path(relpath)

    # Keep URL-supplied paths lexical and safe:
    # - reject absolute targets
    # - reject any path traversal segments
    # This still allows browsing symlink directories that are listed under base.
    if rel.is_absolute() or any(part == ".." for part in rel.parts):
        raise FileNotFoundError(relpath)

    clean_parts = [part for part in rel.parts if part not in ("", ".")]
    target = base.joinpath(*clean_parts)
    if not target.exists():
        raise FileNotFoundError(relpath)
    return target
