"""Upload bundles on disk: tokens, manifests, listing and removal."""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import secrets
import shutil
import tempfile
import time
from typing import Any


UPLOAD_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{8,128}$")
DEFAULT_UPLOAD_TTL_SECONDS = 2 * 24 * 60 * 60
def generate_upload_token() -> str:
    return secrets.token_urlsafe(18)


def is_valid_upload_token(token: str) -> bool:
    return bool(UPLOAD_TOKEN_RE.match(token))


def cleanup_upload_root(upload_root: Path, *, ttl_seconds: int = DEFAULT_UPLOAD_TTL_SECONDS) -> None:
    upload_root.mkdir(parents=True, exist_ok=True)
    now = time.time()
    for entry in upload_root.iterdir():
        if not entry.is_dir():
            continue
        try:
            meta = read_upload_manifest(upload_root, entry.name)
            created = float(meta.get("created_at", 0.0)) if meta else 0.0
        except (OSError, ValueError, TypeError):
            created = 0.0
        if created <= 0:
            created = entry.stat().st_mtime
        if now - created > ttl_seconds:
            shutil.rmtree(entry, ignore_errors=True)


def write_upload_manifest(
    upload_root: Path, token: str, payload: dict[str, Any]
) -> None:
    if not is_valid_upload_token(token):
        raise ValueError("Invalid upload token.")
    target_dir = upload_root / token
    target_dir.mkdir(parents=True, exist_ok=True)
    manifest_path = target_dir / "meta.json"
    serialized = json.dumps(payload, sort_keys=True)
    temporary_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=target_dir, delete=False
        ) as stream:
            temporary_path = Path(stream.name)
            stream.write(serialized)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, manifest_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def read_upload_manifest(upload_root: Path, token: str) -> dict[str, Any] | None:
    if not is_valid_upload_token(token):
        return None
    manifest_path = upload_root / token / "meta.json"
    if not manifest_path.is_file():
        return None
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def remove_upload_bundle(upload_root: Path, token: str) -> None:
    if not is_valid_upload_token(token):
        return
    shutil.rmtree(upload_root / token, ignore_errors=True)


def remove_all_upload_bundles(upload_root: Path) -> tuple[int, int]:
    """Remove viewer-managed upload bundles, leaving unrelated entries intact."""
    removed = 0
    failed = 0
    for item in list_upload_manifests(upload_root):
        token = str(item.get("token", ""))
        if not is_valid_upload_token(token):
            continue
        bundle_path = upload_root / token
        remove_upload_bundle(upload_root, token)
        if bundle_path.exists():
            failed += 1
        else:
            removed += 1
    return removed, failed


def list_upload_manifests(upload_root: Path) -> list[dict[str, Any]]:
    upload_root.mkdir(parents=True, exist_ok=True)
    items: list[dict[str, Any]] = []
    for entry in upload_root.iterdir():
        if not entry.is_dir():
            continue
        token = entry.name
        if not is_valid_upload_token(token):
            continue
        meta = read_upload_manifest(upload_root, token)
        if meta is None:
            continue
        stored_name = str(meta.get("stored_name", ""))
        source_path = upload_root / token / stored_name if stored_name else None
        exists = bool(source_path and source_path.is_file())
        size = int(source_path.stat().st_size) if exists and source_path is not None else 0
        created_default = entry.stat().st_mtime
        try:
            created_at = float(meta.get("created_at", created_default))
        except (TypeError, ValueError):
            created_at = created_default

        item = dict(meta)
        item["token"] = token
        item["exists"] = exists
        item["size"] = size
        item["created_at"] = created_at
        items.append(item)

    items.sort(key=lambda item: float(item.get("created_at", 0.0)), reverse=True)
    return items
