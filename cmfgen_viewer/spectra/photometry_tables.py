"""Operations on canonical photometry tables stored in uploads."""

from __future__ import annotations

import math

from ..formats.tokens import parse_float_token


def merge_photometry_table_text(base_table: str, appended_rows: str) -> tuple[str, int, int]:
    """
    Merge text blocks while removing fully repeated appended rows textually.

    Deduplication is intentionally minimal and only applies to rows being appended:
    - duplicate vs existing base rows,
    - duplicate within the appended batch.
    Existing duplicates already present in base_table are preserved.

    Dedup comparison ignores the optional enabled/disabled flag column so that
    appending an enabled row does not duplicate an already existing disabled row.
    """

    base = base_table.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    extra = appended_rows.replace("\r\n", "\n").replace("\r", "\n").strip("\n")

    if not extra:
        return base, 0, 0

    base_keys: set[str] = set()
    if base:
        for line in base.split("\n"):
            key = _photometry_row_dedup_key(line)
            if key:
                base_keys.add(key)

    unique_appended: list[str] = []
    appended_keys: set[str] = set()
    skipped_duplicates = 0
    for line in extra.split("\n"):
        normalized_line = line.strip()
        if not normalized_line:
            continue
        key = _photometry_row_dedup_key(normalized_line)
        if not key:
            key = normalized_line
        if key in base_keys or key in appended_keys:
            skipped_duplicates += 1
            continue
        appended_keys.add(key)
        unique_appended.append(normalized_line)

    added_count = len(unique_appended)
    if not unique_appended:
        return base, 0, skipped_duplicates

    if not base:
        return "\n".join(unique_appended), added_count, skipped_duplicates
    return f"{base}\n" + "\n".join(unique_appended), added_count, skipped_duplicates


def _photometry_row_dedup_key(raw_line: str) -> str:
    line = str(raw_line or "").strip()
    if not line:
        return ""

    data_part = line
    comment_part = ""
    if "#" in line:
        data_part, comment_part = line.split("#", 1)
        data_part = data_part.strip()
        comment_part = comment_part.strip()

    if data_part:
        tokens = data_part.split()
        if len(tokens) >= 5 and _is_photometry_enabled_token(tokens[4]):
            # Ignore enabled flag (0/1) in dedup comparisons.
            tokens = tokens[:4] + tokens[5:]
        data_part = " ".join(tokens)

    if data_part and comment_part:
        return f"{data_part} # {comment_part}"
    if data_part:
        return data_part
    if comment_part:
        return f"# {comment_part}"
    return line


def _is_photometry_enabled_token(raw_token: object) -> bool:
    parsed = parse_float_token(str(raw_token or ""))
    if parsed is None:
        return False
    value = float(parsed)
    return math.isfinite(value) and (math.isclose(value, 0.0) or math.isclose(value, 1.0))
