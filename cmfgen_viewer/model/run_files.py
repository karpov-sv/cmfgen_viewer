"""Bounded reads, freshness checks and numeric tokens of a model's native run outputs."""

from __future__ import annotations

import math
from pathlib import Path

from ..formats.tokens import parse_float_token


def read_limited_tail(path: Path, limit: int) -> tuple[str, bool]:
    try:
        size = path.stat().st_size
        truncated = size > limit
        with path.open("rb") as handle:
            if truncated:
                handle.seek(size - limit)
                handle.readline()
            payload = handle.read(limit)
    except OSError:
        return "", False
    return payload.decode("utf-8", errors="replace"), truncated


def read_text_tail(path: Path, limit: int = 4 * 1024 * 1024) -> str:
    return read_limited_tail(path, limit)[0]


def finite_float(token: str) -> float | None:
    parsed = parse_float_token(token)
    return parsed if parsed is not None and math.isfinite(parsed) else None


def file_current_for_run(path: Path, run_started_epoch: float | None) -> bool:
    if not path.is_file():
        return False
    if run_started_epoch is None:
        return True
    try:
        return path.stat().st_mtime + 2.0 >= run_started_epoch
    except OSError:
        return False
