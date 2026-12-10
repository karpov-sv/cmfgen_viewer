"""Ranked solver corrections emitted by SUM_STEQ_SOL."""
from __future__ import annotations

import math
from pathlib import Path
import re

from .tokens import parse_float_token

SECTION_RE = re.compile(
    r"^\s*(\d+)\s+largest\s+(reductions|increases)\s+at depth:\s*(\d+)\s*$", re.I
)
MAX_FILE_BYTES = 4 * 1024 * 1024


def read_correction_link(path: Path) -> dict[str, object]:
    """Read a snapshot, preserving section labels independently of correction signs."""
    entries = []
    warnings = []
    try:
        with path.open('rb') as stream:
            payload = stream.read(MAX_FILE_BYTES + 1)
    except OSError:
        return {"entries": [], "warnings": ["CORRECTION_LINK could not be read."]}
    if len(payload) > MAX_FILE_BYTES:
        return {"entries": [], "warnings": ["CORRECTION_LINK exceeds the 4 MiB parsing limit."]}
    section = None
    section_rows = 0
    invalid = 0
    for line in payload.decode('utf-8', errors='replace').splitlines():
        match = SECTION_RE.match(line)
        if match:
            section = (int(match[1]), match[2].lower(), int(match[3]))
            section_rows = 0
            continue
        tokens = line.split()
        if not tokens or 'SOL(J,L)' in line:
            continue
        if section is None:
            invalid += 1
            continue
        count, label, depth = section
        value = parse_float_token(tokens[0]) if len(tokens) == 4 else None
        if (value is None or not math.isfinite(value) or not math.isfinite(100 * value)
                or not tokens[2].isdigit() or not tokens[3].isdigit()
                or depth < 1 or int(tokens[3]) < 1 or section_rows >= count):
            invalid += 1
            continue
        section_rows += 1
        entries.append({
            "depth": depth, "section": label, "rank": section_rows,
            "solution": value, "change_percent": -100 * value,
            "species": tokens[1], "superlevel": int(tokens[2]), "equation": int(tokens[3]),
        })
    if invalid:
        warnings.append(f"Skipped {invalid} unrecognized or invalid row(s).")
    if not entries:
        warnings.append("No supported ranked correction rows were found.")
    return {"entries": entries, "warnings": warnings}
