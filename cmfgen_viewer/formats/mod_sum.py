"""Structured reader for CMFGEN MOD_SUM model summaries."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from .tokens import (
    DIMENSION_RE,
    maybe_number,
    parse_float_token,
    parse_key_value_pairs,
)

DATE_PREFIXES = {
    "Model Started on": "model_started_on",
    "Model Finalized on": "model_finalized_on",
    "Main program last changed on": "main_program_last_changed_on",
    "CMFGEN viewer patch revision": "cmfgen_viewer_patch_revision",
    "CMFGEN upstream release": "cmfgen_upstream_release",
}

SPECIES_ROW_RE = re.compile(
    r"^\s*([A-Za-z0-9]+)\s+([*+\-0-9.EeDd]+)\s+([*+\-0-9.EeDd]+)\s+([*+\-0-9.EeDd]+)\s+([*+\-0-9.EeDd]+)\s*$"
)
CLUMPING_MODEL_RE = re.compile(r"^\s*Running clumped model:\s*(.+?)\s*$")
FILLING_FACTOR_RE = re.compile(r"^\s*Filling factor at boundary is:\s*([+\-0-9.EeDd]+)\s*$")
MAX_CORRECTION_RE = re.compile(r"^\s*Maximum correcion \(%\) on last iteration:\s*([+\-0-9.EeDd]+)\s*$")


def _normalize_key(key: str) -> str:
    normalized = re.sub(r"\s*/\s*", "/", key.strip())
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized


@dataclass
class ModSumData:
    metadata: dict[str, str] = field(default_factory=dict)
    dimensions: dict[str, int] = field(default_factory=dict)
    scalars: dict[str, object] = field(default_factory=dict)
    parameters: dict[str, object] = field(default_factory=dict)
    tau_rows: list[dict[str, object]] = field(default_factory=list)
    species: dict[str, dict[str, int | float | str]] = field(default_factory=dict)
    ions: list[str] = field(default_factory=list)
    time_lines: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    clumping_model: str | None = None
    filling_factor_boundary: float | None = None
    max_correction_pct: float | None = None


def read_mod_sum(path: Path) -> ModSumData:
    """Read scientific values once; presentation adapters handle formatting."""
    data = ModSumData()
    metadata: dict[str, str] = {}
    dimensions: dict[str, int] = {}
    scalars: dict[str, object] = {}
    tau_rows: list[dict[str, object]] = []
    warnings: list[str] = []

    in_species_table = False

    clumping_model: str | None = None
    filling_factor_boundary: float | None = None
    max_correction_pct: float | None = None

    with path.open("r", encoding="utf-8", errors="replace") as handle:
        for line in handle:
            stripped = line.rstrip("\n")
            text = stripped.strip()
            if not text:
                if in_species_table:
                    in_species_table = False
                continue

            matched_date = False
            for prefix, key in DATE_PREFIXES.items():
                marker = f"{prefix}:"
                if text.startswith(marker):
                    metadata[key] = text[len(marker) :].strip()
                    data.time_lines.append(line)
                    matched_date = True
                    break
            if matched_date:
                continue

            for dimension_name, value in DIMENSION_RE.findall(text):
                try:
                    dimensions[dimension_name] = int(value)
                except ValueError:
                    warnings.append(
                        f"Failed to parse dimension: {dimension_name}[{value}]"
                    )

            data.ions.extend(re.findall(r"\b([A-Za-z][A-Za-z0-9]*)\[\d+/\d+\]", text))
            for key, raw in parse_key_value_pairs(text):
                canonical_key = (
                    _normalize_key(key)
                    .replace("R/Rsun", "R_/Rsun")
                    .replace("Log g", "Log_g")
                )
                data.parameters[canonical_key] = maybe_number(raw)

            if "SPECIES" in text and "Mass Fraction" in text:
                in_species_table = True
                continue

            if in_species_table:
                species_match = SPECIES_ROW_RE.match(text)
                if species_match:
                    species = species_match.group(1)
                    parsed_values = [
                        maybe_number(species_match.group(i)) for i in range(2, 6)
                    ]
                    if any(isinstance(value, str) for value in parsed_values):
                        warnings.append(
                            f"Non-numeric abundance value for {species}; original token preserved."
                        )
                    data.species[species] = dict(
                        zip(
                            ("rel_frac", "mass_frac", "z_z_sun", "z_sun"),
                            parsed_values,
                        )
                    )
                    continue
                in_species_table = False

            clumping_match = CLUMPING_MODEL_RE.match(text)
            if clumping_match:
                clumping_model = clumping_match.group(1).strip()
                continue

            filling_match = FILLING_FACTOR_RE.match(text)
            if filling_match:
                parsed = parse_float_token(filling_match.group(1))
                if parsed is not None:
                    filling_factor_boundary = parsed
                continue

            correction_match = MAX_CORRECTION_RE.match(text)
            if correction_match:
                parsed = parse_float_token(correction_match.group(1))
                if parsed is not None:
                    max_correction_pct = parsed
                continue

            if text.startswith("Tau="):
                kv_pairs = parse_key_value_pairs(text)
                if kv_pairs:
                    tau_row: dict[str, object] = {}
                    for key, raw in kv_pairs:
                        tau_row[_normalize_key(key)] = maybe_number(raw)
                    tau_rows.append(tau_row)
                continue

            if "=" in text:
                for key, raw in parse_key_value_pairs(text):
                    scalars[_normalize_key(key)] = maybe_number(raw)

    data.metadata = metadata
    data.dimensions = dimensions
    data.scalars = scalars
    data.tau_rows = tau_rows
    data.warnings = warnings
    data.clumping_model = clumping_model
    data.filling_factor_boundary = filling_factor_boundary
    data.max_correction_pct = max_correction_pct
    return data
