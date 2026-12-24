from __future__ import annotations

from pathlib import Path
import re

DIRECT_INFO_VALUE_RE = re.compile(
    r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\d+)(?:\s+(\d+)\s+([TF]))?\s*$",
    re.IGNORECASE,
)


def read_direct_info(path: Path) -> dict[str, object] | None:
    if not path.is_file():
        return None
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for line in lines:
        match = DIRECT_INFO_VALUE_RE.match(line)
        if not match:
            continue
        nd, recl, word_size, unit_size, int_size, little_endian = match.groups()
        return {
            "nd": int(nd),
            "recl": int(recl),
            "word_size": int(word_size),
            "unit_size": int(unit_size),
            "int_size": int(int_size) if int_size is not None else None,
            "little_endian": little_endian.upper() == "T" if little_endian is not None else None,
            "info_lines": lines,
        }
    return None
