"""Run-level convergence and diagnostic summaries for CMFGEN models."""

from __future__ import annotations

from datetime import datetime
import filecmp
import hashlib
import json
import math
from pathlib import Path
import re

from ..formats.tokens import format_number, parse_float_token, parse_numeric_tokens
from .bulk_convergence import (bulk_steps, checkpoint_temperatures, grey_ratios, recorded_steps,
                               significant_correction)
from .control_files import control_occurrences
from .journal_evidence import effective_iterations, matching_runner_run
from .quality import inspect_quality, step_trend
from .run_files import file_current_for_run, finite_float, read_limited_tail, read_text_tail


MAX_OUTGEN_BYTES = 32 * 1024 * 1024
RUN_MARKER_RE = re.compile(r"^\s*Model started on:\s*(.*?)\s*$", re.MULTILINE)
ITERATION_RE = re.compile(r"Current great iteration count is\s+(\d+)", re.IGNORECASE)
LUMINOSITY_RE = re.compile(
    r"Luminosity of star .*?\(iteration\s+(\d+)\) is:\s*(\S+)\s+(\S+)",
    re.IGNORECASE,
)
POPULATION_CHANGE_RE = re.compile(
    r"Maximum % (increase|decrease) at depth\s+(\d+) is\s+(\S+)\s+\(([^)]*)\).*?iteration\s+(\d+)",
    re.IGNORECASE,
)
SOLVER_CHANGE_RE = re.compile(r"Maximm changes .*? is\s+(\S+)", re.IGNORECASE)
SCALE_RE = re.compile(r"minimum value of scale for Major species is:\s*(\S+)", re.IGNORECASE)
FG_CALLS_RE = re.compile(r"Average number of calls to FG_J_CMF is\s+(\S+)", re.IGNORECASE)
NUM_ITS_RE = re.compile(r"^\s*(\d+)\s+\[NUM_ITS\]", re.MULTILINE)
NT_RE = re.compile(r"\bNT\s*=\s*(\d+)", re.IGNORECASE)
CORRECTION_HEADER_RE = re.compile(r"^\s*Depth\s+(.+)$", re.IGNORECASE)
TIMING_GIT_RE = re.compile(r"^\s*GIT\s+(\S+)\s+(\S+)\s*$", re.MULTILINE)


def run_segments(text: str) -> list[tuple[str | None, str]]:
    markers = list(RUN_MARKER_RE.finditer(text))
    if not markers:
        return [(None, text)] if text.strip() else []
    return [
        (
            marker.group(1).strip() or None,
            text[marker.start() : markers[index + 1].start() if index + 1 < len(markers) else len(text)],
        )
        for index, marker in enumerate(markers)
    ]


def _record_for_iteration(
    records: list[dict[str, object]],
    by_global: dict[int, dict[str, object]],
    iteration: int | None,
) -> dict[str, object] | None:
    if iteration is not None and iteration in by_global:
        return by_global[iteration]
    return records[-1] if records else None


def parse_iteration_records(run_text: str) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    by_global: dict[int, dict[str, object]] = {}
    pending_spectrum_values = False
    current: dict[str, object] | None = None

    for line in run_text.splitlines():
        iteration_match = ITERATION_RE.search(line)
        if iteration_match:
            global_iteration = int(iteration_match.group(1))
            current = {
                "run_iteration": len(records) + 1,
                "global_iteration": global_iteration,
                "lambda_iteration": False,
                "temperature_fixed": False,
                "grey_solution": False,
            }
            records.append(current)
            by_global[global_iteration] = current
            pending_spectrum_values = False
            continue

        luminosity_match = LUMINOSITY_RE.search(line)
        if luminosity_match:
            record = _record_for_iteration(records, by_global, int(luminosity_match.group(1)))
            generated = finite_float(luminosity_match.group(2))
            target = finite_float(luminosity_match.group(3))
            if record is not None and generated is not None and target is not None:
                record["luminosity_generated"] = generated
                record["luminosity_target"] = target
                if target != 0:
                    record["luminosity_difference_percent"] = (
                        100.0 * (generated - target) / abs(target)
                    )
            continue

        population_match = POPULATION_CHANGE_RE.search(line)
        if population_match:
            record = _record_for_iteration(records, by_global, int(population_match.group(5)))
            value = finite_float(population_match.group(3))
            if record is not None and value is not None:
                direction = population_match.group(1).lower()
                record[f"maximum_{direction}_percent"] = value
                record[f"maximum_{direction}_depth"] = int(population_match.group(2))
                record[f"maximum_{direction}_mode"] = population_match.group(4).strip()
            continue

        solver_match = SOLVER_CHANGE_RE.search(line)
        if solver_match and current is not None:
            value = finite_float(solver_match.group(1))
            if value is not None:
                current["solver_maximum_change"] = value
            continue

        if "Largest % change in spectrum for last 5 full iterations" in line:
            pending_spectrum_values = True
            continue
        if pending_spectrum_values:
            values = parse_numeric_tokens(line.strip())
            if current is not None and values and all(math.isfinite(value) for value in values):
                current["spectrum_change_history_percent"] = values[:5]
                current["spectrum_latest_change_percent"] = values[0]
            if line.strip():
                pending_spectrum_values = False
            continue

        scale_match = SCALE_RE.search(line)
        if scale_match and current is not None:
            value = finite_float(scale_match.group(1))
            if value is not None:
                current["major_species_minimum_scale"] = value
            continue
        fg_match = FG_CALLS_RE.search(line)
        if fg_match and current is not None:
            value = finite_float(fg_match.group(1))
            if value is not None:
                current["average_fg_calls"] = value
            continue

        normalized = line.strip().lower()
        if current is not None:
            if "lambda iteration used" in normalized:
                current["lambda_iteration"] = True
            elif "temperature held fixed" in normalized:
                current["temperature_fixed"] = True
            elif "ba matrix **not** computed" in normalized:
                current["ba_computed"] = False
            elif normalized == "ba matrix computed":
                current["ba_computed"] = True
            elif "grey solution was successfully computed" in normalized:
                current["grey_solution"] = True
    return records


def _requested_iterations(model_dir: Path) -> int | None:
    text = read_text_tail(model_dir / "IN_ITS", limit=256 * 1024)
    match = NUM_ITS_RE.search(text)
    return int(match.group(1)) if match else None


def _format_signed_percent(value: float) -> str:
    return f"{value:+.4g}%"


def _format_duration(seconds: float) -> str:
    total = max(0, int(round(seconds)))
    hours, remainder = divmod(total, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _solver_direction(records: list[dict[str, object]]) -> str:
    comparable = [
        float(record["solver_maximum_change"])
        for record in records
        if "solver_maximum_change" in record and not record.get("lambda_iteration")
    ][-5:]
    if len(comparable) < 2:
        return "Not enough comparable iterations for a recent direction."
    decreases = [right < left for left, right in zip(comparable, comparable[1:])]
    increases = [right > left for left, right in zip(comparable, comparable[1:])]
    if all(decreases):
        return f"Decreasing across the last {len(comparable)} non-lambda iterations."
    if all(increases):
        return f"Increasing across the last {len(comparable)} non-lambda iterations."
    ratio = comparable[-1] / comparable[0] if comparable[0] != 0 else 1.0
    if ratio <= 0.8:
        return f"Lower overall but non-monotonic across the last {len(comparable)} comparable iterations."
    if ratio >= 1.25:
        return f"Higher overall and non-monotonic across the last {len(comparable)} comparable iterations."
    return f"Mixed across the last {len(comparable)} comparable iterations."


def _latest_with(records: list[dict[str, object]], key: str) -> dict[str, object] | None:
    return next((record for record in reversed(records) if key in record), None)


def _timing_summary(model_dir: Path, run_started_epoch: float | None) -> dict[str, object] | None:
    path = model_dir / "TIMING"
    if not file_current_for_run(path, run_started_epoch):
        return None
    matches = TIMING_GIT_RE.findall(read_text_tail(path))
    if not matches:
        return None
    elapsed = finite_float(matches[-1][0])
    cpu = finite_float(matches[-1][1])
    if elapsed is None or cpu is None:
        return None
    return {
        "elapsed_seconds": elapsed,
        "cpu_seconds": cpu,
        "elapsed": _format_duration(elapsed),
        "cpu": _format_duration(cpu),
    }


def _summary_cards(
    model_dir: Path,
    records: list[dict[str, object]],
    requested: int | None,
    run_started_epoch: float | None,
) -> list[dict[str, str]]:
    if not records:
        return []
    cards: list[dict[str, str]] = []
    last = records[-1]
    iteration_value = str(len(records))
    if requested is not None:
        iteration_value = f"{len(records)} / {requested}"
    cards.append(
        {
            "label": "Iterations recorded",
            "value": iteration_value,
            "detail": f"Global iteration {records[0]['global_iteration']} → {last['global_iteration']}",
        }
    )

    solver_record = _latest_with(records, "solver_maximum_change")
    if solver_record is not None:
        solver_values = [
            float(record["solver_maximum_change"])
            for record in records
            if "solver_maximum_change" in record
        ]
        cards.append(
            {
                "label": "Latest solver maximum change",
                "value": format_number(solver_record["solver_maximum_change"]),
                "detail": (
                    f"Best in this run: {format_number(min(solver_values))}. "
                    f"{_solver_direction(records)}"
                ),
            }
        )

    luminosity_record = _latest_with(records, "luminosity_difference_percent")
    if luminosity_record is not None:
        cards.append(
            {
                "label": "Latest luminosity difference",
                "value": _format_signed_percent(
                    float(luminosity_record["luminosity_difference_percent"])
                ),
                "detail": (
                    f"Generated {format_number(luminosity_record['luminosity_generated'])}; "
                    f"target {format_number(luminosity_record['luminosity_target'])}."
                ),
            }
        )

    increase_record = _latest_with(records, "maximum_increase_percent")
    decrease_record = _latest_with(records, "maximum_decrease_percent")
    if increase_record is not None or decrease_record is not None:
        values: list[str] = []
        details: list[str] = []
        if increase_record is not None:
            values.append(f"+{format_number(increase_record['maximum_increase_percent'])}%")
            details.append(f"increase at depth {increase_record['maximum_increase_depth']}")
        if decrease_record is not None:
            values.append(f"−{format_number(decrease_record['maximum_decrease_percent'])}%")
            details.append(f"decrease at depth {decrease_record['maximum_decrease_depth']}")
        cards.append(
            {
                "label": "Latest population corrections",
                "value": " / ".join(values),
                "detail": "; ".join(details).capitalize() + ".",
            }
        )

    spectrum_record = _latest_with(records, "spectrum_latest_change_percent")
    if spectrum_record is not None:
        cards.append(
            {
                "label": "Latest full-spectrum change",
                "value": f"{format_number(spectrum_record['spectrum_latest_change_percent'])}%",
                "detail": f"Recorded at global iteration {spectrum_record['global_iteration']}.",
            }
        )

    timing = _timing_summary(model_dir, run_started_epoch)
    if timing is not None:
        cards.append(
            {
                "label": "Recorded runtime",
                "value": str(timing["elapsed"]),
                "detail": f"Accumulated CPU time {timing['cpu']}.",
            }
        )
    return cards


def _trace(
    records: list[dict[str, object]],
    key: str,
    name: str,
    color: str,
    *,
    dash: str | None = None,
) -> dict[str, object] | None:
    selected = [
        record
        for record in records
        if key in record and float(record[key]) > 0 and math.isfinite(float(record[key]))
    ]
    if not selected:
        return None
    line: dict[str, object] = {"color": color, "width": 2}
    if dash:
        line["dash"] = dash
    return {
        "type": "scatter",
        "mode": "lines+markers",
        "name": name,
        "x": [record["global_iteration"] for record in selected],
        "y": [record[key] for record in selected],
        "customdata": [record["run_iteration"] for record in selected],
        "line": line,
        "marker": {"size": 6},
        "hovertemplate": (
            "Global iteration %{x}<br>Run iteration %{customdata}<br>"
            + name
            + "=%{y:.6g}<extra></extra>"
        ),
    }


def convergence_plots(records: list[dict[str, object]]) -> list[dict[str, object]]:
    plots: list[dict[str, object]] = []
    correction_traces = [
        trace
        for trace in (
            _trace(records, "solver_maximum_change", "Solver maximum change", "#0b7285"),
            _trace(records, "maximum_increase_percent", "Maximum increase (%)", "#d94801"),
            _trace(records, "maximum_decrease_percent", "Maximum decrease (%)", "#6741d9"),
            _trace(
                records,
                "spectrum_latest_change_percent",
                "Full-spectrum change (%)",
                "#2b8a3e",
                dash="dot",
            ),
        )
        if trace is not None
    ]
    lambda_records = [
        record
        for record in records
        if record.get("lambda_iteration") and "solver_maximum_change" in record
    ]
    if lambda_records:
        correction_traces.append(
            {
                "type": "scatter",
                "mode": "markers",
                "name": "Lambda iteration",
                "x": [record["global_iteration"] for record in lambda_records],
                "y": [record["solver_maximum_change"] for record in lambda_records],
                "marker": {"symbol": "diamond", "size": 11, "color": "#e03131"},
                "hovertemplate": "Lambda iteration %{x}<br>Solver change=%{y:.6g}<extra></extra>",
            }
        )
    # Keep history available while a new run has no completed solves.
    plots.append(
        {
            "title": "Iteration correction history",
            "overview_order": 1,
            "correction_history": True,
            "history_key": "data",
            "data": correction_traces,
            "layout": {
                "template": "plotly_white",
                "height": 370,
                "margin": {"l": 66, "r": 24, "t": 18, "b": 54},
                "xaxis": {"title": {"text": "Global iteration"}, "showgrid": True},
                "yaxis": {
                    "title": {"text": "Reported change magnitude"},
                    "type": "log",
                    "showgrid": True,
                },
                "legend": {"orientation": "h", "y": -0.24},
                "hovermode": "closest",
            },
            "config": {
                "responsive": True,
                "displaylogo": False,
                "modeBarButtonsToRemove": ["lasso2d", "select2d"],
            },
            "default_x_scale": "linear",
            "default_y_scale": "log",
        }
    )

    luminosity_records = [
        record for record in records if "luminosity_difference_percent" in record
    ]
    plots.append(
        {
            "title": "Luminosity difference history",
            "overview_order": 2,
            "history_key": "luminosity_data",
            "data": [
                {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": "Luminosity difference",
                    "x": [record["global_iteration"] for record in luminosity_records],
                    "y": [record["luminosity_difference_percent"] for record in luminosity_records],
                    "customdata": [record["run_iteration"] for record in luminosity_records],
                    "line": {"color": "#c2255c", "width": 2},
                    "marker": {"size": 6},
                    "hovertemplate": (
                        "Global iteration %{x}<br>Run iteration %{customdata}<br>"
                        "Difference=%{y:+.6g}%<extra></extra>"
                    ),
                }
            ] if luminosity_records else [],
            "layout": {
                "template": "plotly_white",
                "height": 370,
                "margin": {"l": 66, "r": 24, "t": 18, "b": 54},
                "xaxis": {"title": {"text": "Global iteration"}, "showgrid": True},
                "yaxis": {
                    "title": {"text": "Generated − target (%)"},
                    "showgrid": True,
                    "zeroline": True,
                    "zerolinecolor": "#495057",
                },
                "showlegend": False,
                "hovermode": "closest",
            },
            "config": {
                "responsive": True,
                "displaylogo": False,
                "modeBarButtonsToRemove": ["lasso2d", "select2d"],
            },
            "default_x_scale": "linear",
            "default_y_scale": "linear",
        }
    )
    return plots


_PLOT_CONFIG = {"responsive": True, "displaylogo": False, "modeBarButtonsToRemove": ["lasso2d", "select2d"]}


def _plot(title, data, xaxis, yaxis, *, y_scale="linear", legend=True):
    return {
        "title": title,
        "data": data,
        "layout": {
            "template": "plotly_white",
            "height": 370,
            "margin": {"l": 66, "r": 24, "t": 18, "b": 54},
            "xaxis": {"title": {"text": xaxis}, "showgrid": True},
            "yaxis": {"title": {"text": yaxis}, "showgrid": True,
                      **({"type": "log"} if y_scale == "log" else {"zeroline": True})},
            "showlegend": legend,
            "legend": {"orientation": "h", "y": -0.24},
            "hovermode": "closest",
        },
        "config": dict(_PLOT_CONFIG),
        "default_x_scale": "linear",
        "default_y_scale": y_scale,
    }


def bulk_plots(bulk: dict, temperatures: list[dict], grey: list[tuple[float, float]]) -> list[dict[str, object]]:
    """Plots of the quantities that trace-level corrections cannot hide."""
    steps = bulk.get("steps", []) if bulk.get("available") else []
    data = []
    for key, depth_key, name, color, selected in (
        ("temperature_percent", "temperature_depth", "Largest |ΔT/T|", "#e8590c",
         [s for s in steps if s["temperature_percent"] > 0]),
        ("electron_percent", "electron_depth", "Largest |ΔNe/Ne|", "#1971c2",
         [s for s in steps if s["electron_percent"] > 0]),
    ):
        if selected:
            data.append({
                "type": "scatter", "mode": "lines+markers", "name": name,
                "x": [s["global_iteration"] for s in selected], "y": [s[key] for s in selected],
                "customdata": [[s[depth_key], s["mode"]] for s in selected],
                "line": {"color": color, "width": 2},
                "marker": {"size": 7, "symbol": ["diamond" if s["mode"] == "Lambda" else "circle" for s in selected]},
                "hovertemplate": ("Global iteration %{x} (%{customdata[1]})<br>" + name
                                  + "=%{y:.4g}% at depth %{customdata[0]}<extra></extra>"),
            })
    plots = [_plot("Temperature and electron-density corrections", data, "Global iteration",
                   "Largest requested change (%)", y_scale="log")]
    plots[0]["history_key"] = "structural_data"

    grey_data = []
    if grey:
        taus = [tau for tau, _ in grey]
        for level, dash in ((1.0, "dash"), (1.05, "dot"), (0.95, "dot")):
            grey_data.append({"type": "scatter", "mode": "lines", "x": [min(taus), max(taus)], "y": [level, level],
                              "line": {"color": "#868e96", "width": 1, "dash": dash}, "hoverinfo": "skip",
                              "showlegend": False})
        grey_data.append({"type": "scatter", "mode": "lines+markers", "name": "T/T(grey)",
                          "x": taus, "y": [ratio for _, ratio in grey],
                          "line": {"color": "#2b8a3e", "width": 2}, "marker": {"size": 5},
                          "hovertemplate": "log τRoss=%{x:.3g}<br>T/T(grey)=%{y:.4g}<extra></extra>"})
    grey_plot = _plot("Deep temperature versus grey (GREY_SCL_FACOUT)", grey_data, "log τRoss", "T / T(grey)",
                      legend=False)
    if grey:
        # The wind is far from grey; show the photosphere and the diffusion region.
        deep = [ratio for tau, ratio in grey if tau >= -1]
        if deep:
            grey_plot["layout"]["xaxis"]["range"] = [-1, max(tau for tau, _ in grey) + 0.1]
            grey_plot["layout"]["yaxis"]["range"] = [min(0.9, min(deep) - 0.02), max(1.1, max(deep) + 0.02)]
    plots.append(grey_plot)

    profile, change = [], []
    count = len(temperatures)
    for index, item in enumerate(temperatures):
        depths = list(range(1, len(item["temperature"]) + 1))
        shade = 0.35 + 0.65 * (index + 1) / count
        profile.append({"type": "scatter", "mode": "lines", "name": f"Record {item['record']}",
                        "x": depths, "y": item["temperature"],
                        "line": {"color": f"rgba(194, 37, 92, {shade:.2f})", "width": 2 if index == count - 1 else 1},
                        "hovertemplate": f"Record {item['record']}<br>Depth %{{x}}<br>T=%{{y:.6g}} K<extra></extra>"})
        if index:
            previous = temperatures[index - 1]["temperature"]
            delta = [100.0 * (t / p - 1) if p > 0 else 0.0 for t, p in zip(item["temperature"], previous)]
            if any(abs(v) > 1e-9 for v in delta):
                change.append({"type": "scatter", "mode": "lines+markers",
                               "name": f"{temperatures[index - 1]['record']}→{item['record']}",
                               "x": depths, "y": delta, "marker": {"size": 4},
                               "line": {"color": f"rgba(25, 113, 194, {shade:.2f})", "width": 1.5},
                               "hovertemplate": (f"Records {temperatures[index - 1]['record']}→{item['record']}"
                                                 "<br>Depth %{x}<br>ΔT/T=%{y:+.4g}%<extra></extra>")})
    plots.append(_plot("Temperature profile in recent checkpoints", profile, "Depth index", "Temperature (K)"))
    plots.append(_plot("Temperature change between checkpoints", change, "Depth index", "ΔT/T (%)"))
    for plot, order in zip(plots, (0, 3, 4, 5)):
        plot["overview_order"] = order
    return plots


# Native messages after which populations or the grid changed outside a solve.
TRANSITION_MESSAGES = (
    (re.compile(r"^\s*NG Acceleration performed using NG_BAND=\s*\d+\s*$"), "Ng acceleration"),
    (re.compile(r"Revised hydrostatic structure and output new RVSIG_COL file"), "hydrostatic revision"),
    (re.compile(r"Adjusted R grid in ADJUST_R_GRID"), "R-grid revision"),
)
STRUCTURAL_WINDOW = 3
STRUCTURAL_LUMINOSITY_TOLERANCE = 0.01
STRUCTURAL_LUMINOSITY_DRIFT = 0.002


def solution_transitions(run_text: str) -> dict[int, str]:
    """Iteration counters followed by an Ng step or a structure revision, read-only."""
    result, current = {}, None
    for line in run_text.splitlines():
        match = ITERATION_RE.search(line)
        if match:
            current = int(match.group(1))
            continue
        for pattern, label in TRANSITION_MESSAGES:
            if current is not None and pattern.search(line):
                result[current] = label
    return result


def _eps_term(model_dir: Path) -> float | None:
    try:
        rows = control_occurrences((model_dir / "VADAT").read_text(errors="replace")).get("EPS_TERM", [])
        value = parse_float_token(rows[0]["value"]) if len(rows) == 1 else None
    except (OSError, ValueError, TypeError):
        return None
    return value if value is not None and math.isfinite(value) and value > 0 else None


def structural_verdict(steps: list[dict], records: list[dict[str, object]], transitions: dict[int, str],
                       eps: float | None, significant: dict | None = None) -> dict[str, object] | None:
    """Whether temperature, electron density and luminosity have settled.

    The last three solves must all be full variable-T solves with T and Ne
    corrections below EPS_TERM, with no Ng step or structure revision since
    the solve before them, and L/L* within 1% without drifting. Population
    corrections, which trace levels dominate, are judged by the native
    criterion; the largest non-trace one is reported alongside.
    """
    if eps is None or len(steps) < STRUCTURAL_WINDOW:
        return None
    window = steps[-STRUCTURAL_WINDOW:]
    first = window[0]["global_iteration"]
    # Ng steps advance the counter without a solve, so screen from the actual
    # preceding solve rather than first - 1.
    solved = [r.get("global_iteration") for r in records if r.get("solver_maximum_change") is not None]
    preceding = max((counter for counter in solved if isinstance(counter, int) and counter < first), default=first - 1)
    reasons, missing = [], []
    # A newer completed solve whose array is not paired yet (still being
    # written, or beyond the read window) would make this verdict stale.
    newest = max((counter for counter in solved if isinstance(counter, int)), default=None)
    last = window[-1]["global_iteration"]
    if newest is not None and newest > last:
        missing.append(f"the solution array of iteration {newest} is not available yet")
    if any(step["mode"] != "variable T" for step in window):
        reasons.append("the last three solves include Lambda or fixed-T iterations")
    recent = sorted((counter, label) for counter, label in transitions.items() if counter >= preceding)
    if recent:
        counter, label = recent[-1]
        reasons.append(f"{label} after iteration {counter}; still settling")
    temperature = max(step["temperature_percent"] for step in window)
    electrons = max(step["electron_percent"] for step in window)
    if temperature >= eps:
        reasons.append(f"ΔT {temperature:.3g}% ≥ EPS_TERM")
    if electrons >= eps:
        reasons.append(f"ΔNe {electrons:.3g}% ≥ EPS_TERM")
    by_iteration = {}
    for record in records:
        try:
            ratio = float(record["luminosity_generated"]) / float(record["luminosity_target"])
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if math.isfinite(ratio) and ratio > 0:
            by_iteration[record.get("global_iteration")] = ratio
    # Drift needs a luminosity for every solve in the window.
    ratios = [by_iteration[step["global_iteration"]] for step in window if step["global_iteration"] in by_iteration]
    if len(ratios) < len(window):
        missing.append("L/L* is not recorded for all of these iterations")
    else:
        if abs(ratios[-1] - 1) > STRUCTURAL_LUMINOSITY_TOLERANCE:
            reasons.append(f"L/L* {ratios[-1]:.3f} is more than 1% from 1")
        if max(ratios) - min(ratios) > STRUCTURAL_LUMINOSITY_DRIFT:
            reasons.append(f"L/L* drifts by {max(ratios) - min(ratios):.3f}")
    converged = not reasons and not missing
    detail = (f"Iterations {first}–{last}: largest ΔT {temperature:.3g}%, ΔNe {electrons:.3g}% "
              f"(EPS_TERM {eps:g}%)" + (f"; L/L* {ratios[-1]:.4f}" if len(ratios) == len(window) else "") + ".")
    if converged:
        status, label = "converged", "Structurally converged"
    elif reasons:
        status, label = "changing", "Structure still changing"
        detail += " Not yet: " + "; ".join(reasons + missing) + "."
    else:
        # Missing evidence is not a measured change.
        status, label = "incomplete", "Structural evidence incomplete"
        detail += " Cannot assess: " + "; ".join(missing) + "."
    verdict = {"status": status, "label": label, "detail": detail, "reasons": reasons, "missing": missing}
    if converged:
        note = "Structure is converged (see Structural convergence); the native EPS_TERM criterion is held up by "
        if significant is None:
            note += "population corrections."
        elif abs(significant["change_percent"]) < eps:
            note += (f"trace-level population corrections. The largest correction among non-trace levels is "
                     f"{abs(significant['change_percent']):.3g}%, below EPS_TERM.")
        else:
            level = "" if significant["level"] is None else f" level {significant['level']}"
            note += (f"population corrections that include non-trace levels (largest "
                     f"{abs(significant['change_percent']):.3g}%, {significant['ion']}{level} at depth "
                     f"{significant['depth']}), so populations are still settling.")
        verdict["native_note"] = note
    return verdict


def _bulk_card(bulk: dict, records: list[dict[str, object]], *, eps: float | None = None,
               transitions: dict[int, str] | None = None, significant: dict | None = None) -> dict[str, object] | None:
    """One line of the structural quantities, with their recent trend and verdict."""
    if not bulk.get("available"):
        return None
    steps = bulk["steps"]
    variable = [s for s in steps if s["mode"] == "variable T" and s["temperature_percent"] > 0]
    values, details, metrics = [], [], []
    if variable:
        values.append(f"ΔT {variable[-1]['temperature_percent']:.3g}%")
        metrics.append({"label": "ΔT/T", "value": f"{variable[-1]['temperature_percent']:.3g}%"})
        recent = [s["temperature_percent"] for s in variable][-3:]
        trend = step_trend(recent)
        if trend:
            details.append(f"Temperature corrections {trend} over the last three variable-T solves ("
                           + " → ".join(f"{v:.3g}%" for v in recent) + ").")
    else:
        details.append("No variable-temperature solve in this run yet.")
    values.append(f"ΔNe {steps[-1]['electron_percent']:.3g}%")
    metrics.append({"label": "ΔNe/Ne", "value": f"{steps[-1]['electron_percent']:.3g}%"})
    luminosity = [r for r in records if "luminosity_generated" in r and r.get("luminosity_target")]
    if luminosity:
        ratios = [float(r["luminosity_generated"]) / float(r["luminosity_target"]) for r in luminosity]
        values.append(f"L/L* {ratios[-1]:.3f}")
        metrics.append({"label": "L/L*", "value": f"{ratios[-1]:.3f}"})
        if len(ratios) >= 2:
            window = ratios[-5:]
            drift = 100.0 * (window[-1] - window[0])
            details.append(f"L/L* changed by {drift:+.2g} points over the last {len(window)} iterations.")
    spectrum = _latest_with(records, "spectrum_latest_change_percent")
    if spectrum is not None:
        values.append(f"spectrum {format_number(spectrum['spectrum_latest_change_percent'])}%")
        metrics.append({"label": "Spectrum change", "value": f"{format_number(spectrum['spectrum_latest_change_percent'])}%"})
    if significant is not None:
        level = "" if significant["level"] is None else f" level {significant['level']}"
        metrics.append({"label": "Largest non-trace correction",
                        "value": f"{abs(significant['change_percent']):.3g}%"})
        details.append(f"Largest population correction among levels holding at least 10⁻⁴ of their element: "
                       f"{significant['change_percent']:+.3g}% ({significant['ion']}{level}, depth "
                       f"{significant['depth']}).")
    if bulk.get("note"):
        details.append(bulk["note"])
    card = {"kind": "structural", "label": "Structural convergence", "metrics": metrics,
            "value": " · ".join(values), "detail": " ".join(details)}
    verdict = structural_verdict(steps, records, transitions or {}, eps, significant)
    if verdict:
        card["verdict"] = verdict
    return card


def parse_run_started_epoch(started_at: str | None) -> float | None:
    if not started_at:
        return None
    try:
        return datetime.strptime(started_at, "%d-%b-%Y %H:%M:%S").astimezone().timestamp()
    except ValueError:
        return None


def structural_steps_since(model_dir: Path, since_offset: int) -> dict[str, object]:
    """Largest T/Ne corrections of the run that started when STEQ_VALS had ``since_offset`` bytes.

    The runner stores these in its journal: STEQ_VALS keeps growing, so later
    runs cannot tell which of its arrays belonged to an earlier invocation.
    """
    text, _ = read_limited_tail(model_dir / "OUTGEN", MAX_OUTGEN_BYTES)
    runs = run_segments(text)
    if not runs:
        return {"steps": [], "reason": "OUTGEN has no readable run data."}
    started_at, run_text = runs[-1]
    bulk = bulk_steps(model_dir, parse_iteration_records(run_text), parse_run_started_epoch(started_at),
                      since_offset=since_offset)
    if not bulk.get("available"):
        return {"steps": [], "reason": bulk.get("reason", "")}
    return {"steps": bulk["steps"], "limited": bool(bulk.get("limited"))}


JOURNAL_RUN_RE = re.compile(r"^\d{8}T\d{6}Z-[a-f0-9]{8}$")
JOURNAL_SEARCH_LIMIT = 50
JOURNAL_RESULT_BYTES = 8 * 1024 * 1024


def _tail_digest(path: Path, size: int) -> str | None:
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, size - 64 * 1024))
            return hashlib.blake2b(stream.read(), digest_size=16).hexdigest()
    except OSError:
        return None


def journal_structural_steps(model_dir: Path, outgen: Path) -> tuple[str, list[dict]] | None:
    """Steps a finished run recorded in its journal, if ``outgen`` is that run's archived log.

    An automatic rollback restores OUTGEN with the checkpoint but leaves
    STEQ_VALS holding the arrays of the undone attempt, so the restored
    run's own steps can only come from its journal.
    """
    root = model_dir / ".cmfgen-runs"
    try:
        info = outgen.stat()
        if root.is_symlink() or not root.is_dir():
            return None
        names = sorted((p.name for p in root.iterdir() if JOURNAL_RUN_RE.fullmatch(p.name)), reverse=True)
    except OSError:
        return None
    digest = None
    for name in names[:JOURNAL_SEARCH_LIMIT]:
        folder = root / name
        log, result = folder / "main" / "OUTGEN", folder / "result.json"
        try:
            if any(path.is_symlink() for path in (folder, folder / "main", log, result)):
                continue
            if not log.is_file() or log.stat().st_size != info.st_size:
                continue
            digest = digest or _tail_digest(outgen, info.st_size)
            if digest is None or _tail_digest(log, info.st_size) != digest:
                continue
            # Size and tail only pre-filter: runs can end with identical output. filecmp
            # caches the full comparison by both files' stat signatures.
            if not filecmp.cmp(outgen, log, shallow=False):
                continue
            if not result.is_file() or result.stat().st_size > JOURNAL_RESULT_BYTES:
                return None
            report = json.loads(result.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            return None
        steps = recorded_steps(report.get("structural_steps")) if isinstance(report, dict) else []
        return (name, steps) if steps else None
    return None


def _same_steps(live: list[dict], recorded: list[dict]) -> bool:
    """Whether every live step comes from the very array the run recorded for that iteration.

    Equal T and Ne maxima are not enough: an undone attempt's array can share
    them while differing in depth or in the ions it corrects.
    """
    by_iteration = {step["global_iteration"]: step for step in recorded}
    for step in live:
        other = by_iteration.get(step["global_iteration"])
        if other is None or not other.get("array") or step.get("array") != other["array"]:
            return False
    return bool(live)


def _recorded_or_live_steps(model_dir: Path, outgen: Path, records: list[dict], live: dict) -> dict:
    """Prefer what a finished run recorded over arrays whose provenance cannot be checked.

    When ``outgen`` is a finished run's archived log (as after an automatic
    rollback), STEQ_VALS may end with arrays of a later, undone attempt, and
    those can even reproduce the restored run's printed maxima. The live
    pairing is kept only if it agrees with the run's recorded steps.
    """
    if not records:
        return live
    recorded = journal_structural_steps(model_dir, outgen)
    if recorded is None:
        return live
    completed = {r["global_iteration"] for r in records}
    steps = [step for step in recorded[1] if step["global_iteration"] in completed]
    if not steps:
        return live
    if live.get("available") and _same_steps(live["steps"], steps):
        return live
    # Without the solution array, ion-level corrections stay unavailable.
    return {"available": True, "steps": steps, "limited": False, "pending_iteration": False,
            "journal": recorded[0],
            "note": f"Recorded by run {recorded[0]} when it finished; STEQ_VALS now ends with arrays "
                    "from a later attempt."}


def correction_summary(
    model_dir: Path,
    run_started_epoch: float | None,
) -> dict[str, object]:
    path = model_dir / "CORRECTION_SUM"
    if not path.is_file():
        return {"available": False}
    current = file_current_for_run(path, run_started_epoch)
    result: dict[str, object] = {"available": True, "current": current, "path": "CORRECTION_SUM"}
    if not current:
        return result
    lines = read_text_tail(path).splitlines()
    nt = next(
        (int(match.group(1)) for line in lines if (match := NT_RE.search(line))),
        None,
    )
    header_index: int | None = None
    labels: list[str] = []
    for index, line in enumerate(lines):
        match = CORRECTION_HEADER_RE.match(line)
        if match:
            header_index = index
            labels = match.group(1).split()
            break
    rows: list[tuple[int, list[int]]] = []
    if header_index is not None:
        for line in lines[header_index + 1 :]:
            tokens = line.split()
            if len(tokens) != len(labels) + 1 or not all(token.isdigit() for token in tokens):
                continue
            rows.append((int(tokens[0]), [int(token) for token in tokens[1:]]))
    selected: list[dict[str, object]] = []
    for wanted in ("100.0%", "10.0%", "1.0%", "0.1%", "0.01%"):
        if wanted not in labels or not rows:
            continue
        column = labels.index(wanted)
        maximum = max(values[column] for _depth, values in rows)
        depths = [depth for depth, values in rows if values[column] == maximum and maximum > 0]
        selected.append(
            {
                "threshold": wanted,
                "maximum_count": maximum,
                "depth": depths[0] if depths else None,
                "nonzero_depths": sum(values[column] > 0 for _depth, values in rows),
            }
        )
    result.update({"nt": nt, "depth_rows": len(rows), "thresholds": selected})
    return result


def _warning_summary(
    model_dir: Path,
    run_text: str,
    run_started_epoch: float | None,
) -> list[dict[str, object]]:
    groups: list[dict[str, object]] = []
    boundary_matches = re.findall(
        r"J\(mom\) and J\(ray\) differ by more than\s+(\d+)%",
        run_text,
        flags=re.IGNORECASE,
    )
    if boundary_matches:
        groups.append(
            {
                "label": "Outer-boundary radiation discrepancy",
                "detail": (
                    f"Reported in {len(boundary_matches)} iteration(s); largest stated threshold "
                    f"was {max(int(value) for value in boundary_matches)}%."
                ),
                "path": "OUTGEN",
                "level": "warning",
            }
        )
    if re.search(r"bad oscillator strengths", run_text, flags=re.IGNORECASE):
        groups.append(
            {
                "label": "Oscillator-strength warning",
                "detail": "OUTGEN reports at least one suspect oscillator-strength entry.",
                "path": "OUTGEN",
                "level": "warning",
            }
        )

    warnings_path = model_dir / "WARNINGS"
    if not file_current_for_run(warnings_path, run_started_epoch):
        return groups
    warnings = read_text_tail(warnings_path)
    if "Max. cont. freq may be too small" in warnings:
        groups.append(
            {
                "label": "Continuum frequency range",
                "detail": "WARNINGS says the maximum continuum frequency may be too small while X-rays are present.",
                "path": "WARNINGS",
                "level": "warning",
            }
        )
    ion_matches = re.findall(
        r"^\s*(\S+)\s+may need to be included in the model\s*\(IF\s*~\s*([^)]*)\)",
        warnings,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    if ion_matches:
        ions: dict[str, str] = {}
        for ion, fraction in ion_matches:
            ions[ion] = fraction.strip()
        groups.append(
            {
                "label": "Potentially omitted ion stages",
                "detail": ", ".join(f"{ion} (IF ~ {fraction})" for ion, fraction in ions.items()),
                "path": "WARNINGS",
                "level": "warning",
            }
        )
    weak_matches = re.findall(
        r"Warning\*+\s*---\s*(\d+) weak transitions cut .*?---\s*(\S+)",
        warnings,
        flags=re.IGNORECASE,
    )
    if weak_matches:
        total = sum(int(count) for count, _source in weak_matches)
        source_label = "oscillator file" if len(weak_matches) == 1 else "oscillator files"
        groups.append(
            {
                "label": "Weak transitions cut",
                "detail": f"{total:,} transitions across {len(weak_matches)} {source_label}.",
                "path": "WARNINGS",
                "level": "info",
            }
        )
    format_warnings = set(
        re.findall(r"Warning -- FORMAT Date not found in oscilator file:(\S+)", warnings)
    )
    if format_warnings:
        groups.append(
            {
                "label": "Atomic-data format metadata",
                "detail": "Missing FORMAT dates: " + ", ".join(sorted(format_warnings)) + ".",
                "path": "WARNINGS",
                "level": "info",
            }
        )
    return groups


def inspect_model_convergence(
    model_dir: Path,
    *,
    outgen_path: Path | None = None,
) -> dict[str, object]:
    """Summarize the latest appended OUTGEN run and its current diagnostics."""
    outgen = outgen_path if outgen_path is not None else model_dir / "OUTGEN"
    if not outgen.is_file():
        return {
            "available": False,
            "source_path": "OUTGEN",
            "diagnostic_links": [],
        }
    text, truncated = read_limited_tail(outgen, MAX_OUTGEN_BYTES)
    runs = run_segments(text)
    if not runs:
        return {
            "available": True,
            "has_iterations": False,
            "source_path": "OUTGEN",
            "started_at": None,
            "run_count": 0,
            "run_count_is_lower_bound": truncated,
            "warnings": [],
            "message": "OUTGEN is empty or has no readable run data.",
            "plots": convergence_plots([]),
            "diagnostic_links": ["OUTGEN"],
        }
    started_at, run_text = runs[-1]
    records = parse_iteration_records(run_text)
    started_epoch = parse_run_started_epoch(started_at)
    requested = _requested_iterations(model_dir)
    # A runner --iterations override is restored after the run; use what that run requested.
    evidence = matching_runner_run(model_dir, "main") if outgen == model_dir / "OUTGEN" else None
    run_requested = effective_iterations(evidence) if evidence else None
    if run_requested is not None:
        requested = run_requested
    correction = correction_summary(model_dir, started_epoch)
    bulk = _recorded_or_live_steps(model_dir, outgen, records, bulk_steps(model_dir, records, started_epoch))
    quality = inspect_quality(model_dir, records, run_text, started_epoch, requested, correction, bulk=bulk,
                              requested_by_run=run_requested is not None)
    cards = _summary_cards(model_dir, records, requested, started_epoch)
    card = _bulk_card(bulk, records, eps=_eps_term(model_dir), transitions=solution_transitions(run_text),
                      significant=significant_correction(model_dir, bulk) if bulk.get("available") else None)
    if card:
        cards.append(card)
    return {
        "available": True,
        "has_iterations": bool(records),
        "source_path": "OUTGEN",
        "started_at": started_at,
        "run_count": len(runs),
        "run_count_is_lower_bound": truncated,
        "requested_iterations": requested,
        "iterations": records,
        "cards": cards,
        "plots": convergence_plots(records) + bulk_plots(
            bulk, checkpoint_temperatures(model_dir), grey_ratios(model_dir, started_epoch)),
        "bulk": {key: bulk[key] for key in ("available", "reason", "limited", "journal", "note") if key in bulk},
        "structural_verdict": (card or {}).get("verdict"),
        "correction_summary": correction,
        "quality": quality,
        "warnings": _warning_summary(model_dir, run_text, started_epoch),
        "diagnostic_links": [
            name
            for name in ("OUTGEN", "CORRECTION_SUM", "CORRECTION_LINK", "WARNINGS", "TIMING", "J_COMP", "HYDRO", "OBSFLUX", "MEANOPAC")
            if (model_dir / name).is_file()
        ],
        "message": (
            "No iteration markers have been recorded in the latest OUTGEN run yet."
            if not records
            else ""
        ),
    }
