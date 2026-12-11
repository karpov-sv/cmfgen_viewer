"""MOD_SUM file preview."""

from __future__ import annotations

from pathlib import Path

from ..formats.mod_sum import ModSumData, read_mod_sum
from ..formats.tokens import format_number


def parse_mod_sum(path: Path) -> dict[str, object]:
    return present_mod_sum(read_mod_sum(path))


def present_mod_sum(data: ModSumData) -> dict[str, object]:
    metadata, dimensions, scalars = data.metadata, data.dimensions, data.scalars
    tau_rows, warnings = data.tau_rows, data.warnings
    clumping_model = data.clumping_model
    filling_factor_boundary = data.filling_factor_boundary
    max_correction_pct = data.max_correction_pct
    species_rows = [
        [
            species,
            *(
                format_number(values[key])
                for key in ("rel_frac", "mass_frac", "z_z_sun", "z_sun")
            ),
        ]
        for species, values in data.species.items()
    ]

    summary_rows: list[list[str]] = []
    for key in [
        "model_started_on",
        "model_finalized_on",
        "main_program_last_changed_on",
        "cmfgen_viewer_patch_revision",
        "cmfgen_upstream_release",
    ]:
        if key in metadata:
            summary_rows.append([key, metadata[key]])

    dimension_rows = [[key, str(value)] for key, value in sorted(dimensions.items())]

    scalar_rows = [[key, format_number(value)] for key, value in scalars.items()]
    scalar_rows = scalar_rows[:30]

    tau_table_rows: list[list[str]] = []
    tau_columns: list[str] = []
    if tau_rows:
        seen_columns: list[str] = []
        for row in tau_rows:
            for key in row:
                if key not in seen_columns:
                    seen_columns.append(key)
        tau_columns = seen_columns
        for row in tau_rows:
            tau_table_rows.append(
                [format_number(row.get(column, "")) for column in tau_columns]
            )

    clumping_rows: list[list[str]] = []
    if clumping_model is not None:
        clumping_rows.append(["model", clumping_model])
    if filling_factor_boundary is not None:
        clumping_rows.append(
            ["filling_factor_boundary", format_number(filling_factor_boundary)]
        )
    if max_correction_pct is not None:
        clumping_rows.append(
            ["max_correction_percent_last_iteration", format_number(max_correction_pct)]
        )

    tables: list[dict[str, object]] = [
        {
            "title": "Dimensions",
            "columns": ["Name", "Value"],
            "rows": dimension_rows,
        }
    ]
    if scalar_rows:
        tables.append(
            {
                "title": "Key scalars",
                "columns": ["Name", "Value"],
                "rows": scalar_rows,
            }
        )
    if tau_table_rows and tau_columns:
        tables.append(
            {
                "title": "Tau diagnostics",
                "columns": tau_columns,
                "rows": tau_table_rows,
            }
        )
    if species_rows:
        tables.append(
            {
                "title": "Abundance table",
                "columns": [
                    "Species",
                    "Rel. # Fraction",
                    "Mass Fraction",
                    "Z/Z(sun)",
                    "Z(sun)",
                ],
                "rows": species_rows,
            }
        )
    if clumping_rows:
        tables.append(
            {
                "title": "Clumping",
                "columns": ["Field", "Value"],
                "rows": clumping_rows,
            }
        )

    return {
        "parser": "MOD_SUM",
        "title": "MOD_SUM model summary",
        "summary_table": {
            "title": "Run metadata",
            "columns": ["Field", "Value"],
            "rows": summary_rows,
        },
        "tables": tables,
        "plots": [],
        "warnings": warnings,
    }
