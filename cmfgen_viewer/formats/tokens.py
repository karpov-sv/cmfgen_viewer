"""Numeric and key-value tokens of CMFGEN text outputs, and number display."""

from __future__ import annotations

import re

FLOAT_TOKEN_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][+-]?\d+)?$")
FORTRAN_MISSING_E_RE = re.compile(r"^([+-]?(?:\d+(?:\.\d*)?|\.\d+))([+-]\d+)$")
DIMENSION_RE = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\[(\d+)\]")


def parse_float_token(token: str) -> float | None:
    """Parse numeric token, including Fortran forms like 3.9241-115."""
    value = token.strip().rstrip(",;")
    if not value:
        return None

    value = value.replace("D", "E").replace("d", "e")
    if FLOAT_TOKEN_RE.match(value):
        try:
            return float(value)
        except ValueError:
            return None

    match = FORTRAN_MISSING_E_RE.match(value)
    if match:
        try:
            return float(f"{match.group(1)}E{match.group(2)}")
        except ValueError:
            return None

    return None


def parse_numeric_tokens(line: str) -> list[float]:
    values: list[float] = []
    for token in line.split():
        parsed = parse_float_token(token)
        if parsed is None:
            return []
        values.append(parsed)
    return values


def parse_key_value_pairs(line: str) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    pattern = r"([A-Za-z0-9_*()./%+-][A-Za-z0-9_*()./%+\- ]*?)\s*=\s*([^\s]+)"
    for match in re.finditer(pattern, line):
        key = normalize_space(match.group(1))
        pairs.append((key, match.group(2)))
    return pairs


def normalize_space(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def maybe_number(value: str) -> int | float | str:
    parsed = parse_float_token(value)
    if parsed is None:
        return value.strip()
    if float(parsed).is_integer():
        return int(parsed)
    return parsed


def format_number(value: object) -> str:
    if isinstance(value, (int, float)):
        numeric = float(value)
        if numeric == 0.0:
            return "0"
        if abs(numeric) >= 1.0e4 or abs(numeric) < 1.0e-3:
            return f"{numeric:.4e}"
        if numeric.is_integer():
            return str(int(numeric))
        return f"{numeric:.6g}"
    return str(value)
