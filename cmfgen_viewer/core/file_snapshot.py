"""Identity and content digest of a file at one moment."""

from __future__ import annotations

import hashlib
from pathlib import Path


def snapshot(path: Path) -> dict:
    result = {"path": str(path), "exists": path.is_file()}
    if result["exists"]:
        info = path.stat()
        result.update(size=info.st_size, mtime_ns=info.st_mtime_ns, ctime_ns=info.st_ctime_ns)
        result["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest() if info.st_size <= 2 * 1024**2 else None
    return result
