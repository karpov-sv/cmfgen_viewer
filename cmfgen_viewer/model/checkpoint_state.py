"""Read-only detection of native CMFGEN checkpoint state.

Pointer semantics follow SCR_READ_V2. Recognized binary records receive a
numerical check; MODEL provides a consistency check, not atomic provenance.
"""

import math
import os
import re
from pathlib import Path

from .control_files import control_occurrences
from ..formats.tokens import parse_float_token
from .checkpoint_health import inspect_checkpoint_health
from .validation import validate_rvtj_core


RESTART_FILES = ("POINT1", "POINT2", "SCRTEMP")
# Files that together make up a main-solution state, including restart files.
MAIN_STATE_FILES = (
    "POINT1",
    "POINT2",
    "SCRTEMP",
    "NEW_POINT1",
    "NEW_POINT2",
    "NEW_SCRTEMP",
    "MODEL",
    "RVTJ",
    "MOD_SUM",
    "EDDFACTOR",
    "EDDFACTOR_INFO",
    "ES_J_CONV",
    "ES_J_CONV_INFO",
    "J_COMP",
    "MEANOPAC",
    "TRANS_INFO",
)


# OPEN_RW_EDDFACTOR reuses these when COMP_F=F and stops when the depth
# count recorded in EDDFACTOR_INFO differs from ND (ND_EXT with INC_GRID=T).
EDDFACTOR_FILES = ("EDDFACTOR", "EDDFACTOR_INFO")


def model_layout_against_spec(model: Path, spec: dict | None = None) -> dict | None:
    """Compare the MODEL header of the latest run with MODEL_SPEC.

    Returns None without a MODEL file; otherwise ``depths_match`` and
    ``ions_match`` (True, False, or None when the header lacks that metadata)
    and the header's total number of variables, if recorded.
    """
    model = Path(model)
    metadata = model / "MODEL"
    if not metadata.is_file():
        return None
    if spec is None:
        spec = control_occurrences((model / "MODEL_SPEC").read_text())
    with metadata.open(errors="replace") as handle:
        header = handle.read(65536).split("\f", 1)[0]
    try:
        nd = int(spec["ND"][0]["value"])
    except (KeyError, IndexError, ValueError):
        nd = None
    old_nd = re.search(r"^\s*(\d+)\s+!Number of depth points", header, re.M)
    variables = re.search(r"^\s*(\d+)\s+!Total number of variables", header, re.M)
    old_ions = {m[1].upper(): (int(m[2]), int(m[3])) for m in re.finditer(
        r"^\s*([A-Za-z][A-Za-z0-9]*)\s+(\d+)\s+(\d+)\s+[0-9]+\.[0-9]+", header, re.M)}
    current = {}
    for key, rows in spec.items():
        if key.endswith(("_ISF", "_NSF")):
            try:
                numbers = [int(v.strip()) for v in rows[0]["value"].split(",")]
                ns, nf = numbers[-2:]
                if ns > 0:
                    current[key[:-4]] = (nf, ns)
            except ValueError:
                continue  # General ion preflight reports this.
    return {"depths_match": None if not old_nd or nd is None else int(old_nd[1]) == nd,
            "ions_match": None if not old_ions else current == old_ions,
            "variables": int(variables[1]) if variables else None}


def eddfactor_depth_mismatch(model):
    """Return (cached ND, MODEL_SPEC ND) when CMFGEN would reject EDDFACTOR_INFO."""
    try:
        info = model / "EDDFACTOR_INFO"
        if info.is_symlink() or not info.is_file() or info.stat().st_size > 4096:
            return None
        vadat = control_occurrences((model / "VADAT").read_text())
        spec = control_occurrences((model / "MODEL_SPEC").read_text()).get("ND", [])

        def enabled(key):
            rows = vadat.get(key, [])
            return len(rows) == 1 and rows[0]["value"].upper().strip(".") in {"T", "TRUE"}

        # INC_GRID=T compares with the extended grid, which preflight cannot derive.
        if enabled("COMP_F") or enabled("INC_GRID") or len(spec) != 1:
            return None
        rows = [line.split("!", 1)[0].split() for line in info.read_text(errors="replace").splitlines()]
        if len(rows) < 3 or rows[0] != ["12-Apr-2017"] or rows[1] != ["23-Jan-2017"] or len(rows[2]) != 6:
            return None  # Unrecognized layouts are never interpreted.
        cached, current = int(rows[2][0]), int(spec[0]["value"])
    except (OSError, UnicodeError, ValueError):
        return None
    return (cached, current) if cached != current else None


def read_pointer(path):
    if path.stat().st_size > 8192:
        raise ValueError("pointer file is unexpectedly large")
    lines = path.read_text().splitlines()
    modern = bool(lines and "!Format date" in lines[0])
    row = lines[1] if modern and len(lines) > 1 else lines[0] if lines else ""
    fields = row.split("!", 1)[0].replace(",", " ").split()
    required = 5 if modern else 4
    if len(fields) < required:
        raise ValueError("incomplete pointer record")
    record, iterations, writes, last_ng = (int(v) for v in fields[:4])
    if record < 1 or iterations < 0 or writes < 0:
        raise ValueError("invalid record or iteration counters")
    logical = fields[4].upper().strip(".") if modern else "F"
    if logical not in {"T", "F", "TRUE", "FALSE"}:
        raise ValueError("invalid WR_RVS logical")
    return {"file": path.name, "record": record, "iterations": iterations,
            "writes": writes, "last_ng": last_ng,
            "writes_rvsig": logical in {"T", "TRUE"},
            "format_date": lines[0].split("!", 1)[0].strip() if modern else None}


def inspect_restart(model, *, fresh_start=False):
    errors, warnings = [], []
    present = [name for name in RESTART_FILES if (model / name).exists() or (model / name).is_symlink()]
    result = {"requested": "fresh" if fresh_start else "auto", "mode": "fresh",
              "present_files": present, "pointer": None, "health": {"status": "not_checked"},
              "binary_health": {"status": "not_checked"},
              "errors": errors, "warnings": warnings}
    for name in present:
        path = model / name
        if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
            errors.append(f"Unsafe restart file {name}: require an unshared regular file")
        elif not os.access(path, os.R_OK):
            errors.append(f"Restart file is not readable: {name}")
    if errors or fresh_start or not present:
        result["message"] = "Explicit fresh start: retire checkpoints and use *_IN" if fresh_start else "Fresh start from *_IN"
        return result
    failures = []
    for name in ("POINT1", "POINT2"):
        if name not in present:
            continue
        try:
            result["pointer"] = read_pointer(model / name)
            break
        except (OSError, ValueError, UnicodeError) as exc:
            failures.append(f"{name}: {exc}")
    if result["pointer"] is None:
        if failures:
            errors.append("No usable restart pointer: " + "; ".join(failures) + ". Repair the checkpoint or use --fresh-start.")
            result["mode"] = "invalid"
        else:
            warnings.append("SCRTEMP has no pointer files; CMFGEN will start fresh from *_IN.")
    elif "SCRTEMP" not in present or (model / "SCRTEMP").stat().st_size == 0:
        errors.append("Restart pointer exists but SCRTEMP is missing or empty; repair the checkpoint or use --fresh-start.")
        result["mode"] = "invalid"
    else:
        result["mode"] = "continuation"
        warnings.extend(f"Using POINT2 fallback after {failure}" for failure in failures)
        warnings.append("Continuation checks do not certify convergence or complete atomic-data compatibility.")
        rvtj = model / "RVTJ"
        if rvtj.is_file():
            try:
                validate_rvtj_core(rvtj, model / "MODEL_SPEC")
            except (OSError, ValueError, UnicodeError) as exc:
                result["health"] = {"status": "failed", "source": "RVTJ", "problem": str(exc)}
                errors.append(
                    f"Checkpoint health check failed: invalid RVTJ core ({exc}). "
                    "The restart may be poisoned; recover a known-good checkpoint or use --fresh-start."
                )
            else:
                result["health"] = {
                    "status": "passed",
                    "source": "RVTJ",
                    "evidence": "finite positive radius, temperature, and electron-density vectors",
                }
        else:
            result["health"] = {"status": "unavailable", "source": "RVTJ"}
            warnings.append("RVTJ is absent; the text atmosphere cross-check is unavailable.")
        spec = control_occurrences((model / "MODEL_SPEC").read_text())
        nd = None
        try:
            nd = int(spec["ND"][0]["value"])
            if (model / "SCRTEMP").stat().st_size < max(1, nd) * 3 * 8:
                errors.append("SCRTEMP is too short even for the radius/velocity/gradient vectors; use a valid checkpoint or --fresh-start.")
        except (KeyError, IndexError, ValueError):
            pass  # General control preflight reports malformed dimensions.
        layout = model_layout_against_spec(model, spec)
        if layout is None:
            warnings.append("MODEL is absent; checkpoint dimension/ion compatibility cannot be cross-checked.")
        else:
            if layout["depths_match"] is False:
                errors.append("Restart MODEL depth count differs from MODEL_SPEC; review checkpoint compatibility or use --fresh-start.")
            if layout["ions_match"] is False:
                errors.append("Restart MODEL ion/level layout differs from MODEL_SPEC; review checkpoint compatibility or use --fresh-start.")
            if layout["depths_match"] is None or layout["ions_match"] is None:
                warnings.append("MODEL does not provide complete recognizable checkpoint dimension/ion metadata.")
        vadat = control_occurrences((model / "VADAT").read_text())
        if not result["pointer"]["writes_rvsig"] and any(
            vadat.get(key) and vadat[key][0]["value"].upper() == "T" for key in ("DO_HYDRO", "REV_RGRID")
        ):
            errors.append("DO_HYDRO/REV_RGRID requires a checkpoint with WR_RVS=T; use --fresh-start or convert the checkpoint natively.")
        try:
            binary = inspect_checkpoint_health(model, result['pointer'])
        except (OSError, ValueError, UnicodeError) as exc:
            binary = {'status': 'failed', 'source': 'SCRTEMP', 'problem': str(exc)}
        result['binary_health'] = binary
        if binary['status'] == 'failed':
            result['health'] = binary
            errors.append('Checkpoint health check failed: ' + binary['problem'] +
                          '. Preserve the failed state and recover a reviewed finite checkpoint or use --fresh-start.')
        elif binary['status'] == 'passed' and result['health']['status'] != 'failed':
            result['health'] = binary
        elif binary['status'] == 'unavailable':
            warnings.append('Binary checkpoint health is unverified: ' + binary['reason'])
    pointer = result["pointer"]
    result["message"] = (f"Continuation from {pointer['file']} (saved iteration {pointer['iterations']}, record {pointer['record']})"
                         if result["mode"] == "continuation" else "Fresh start from *_IN" if result["mode"] == "fresh" else "Invalid restart state")
    return result


def ignored_grid_controls(vadat_text, grid):
    """Describe VADAT velocity-law controls a continuation would ignore.

    On a continuation CMFGEN reads R, V and SIGMA from SCRTEMP and evaluates
    the velocity law only for a new model. STARPCYG_V3 (VEL_LAW 3 and 6) sets
    R(ND)=RSTAR, R(1)=RMAX*RSTAR and V(ND)=VCORE exactly, so these controls
    can be compared with the checkpoint grid. VPHOT, SCL_HT, VINF and BETA
    shape the interior and are not checked.
    """
    controls = control_occurrences(vadat_text)

    def number(key):
        rows = controls.get(key, [])
        value = parse_float_token(rows[0]["value"]) if len(rows) == 1 else None
        return value if value is not None and math.isfinite(value) else None

    hydro = controls.get("DO_HYDRO", [])
    if number("VEL_LAW") not in (3.0, 6.0) or (
            len(hydro) == 1 and hydro[0]["value"].upper().strip(".") in {"T", "TRUE"}):
        return None
    actual = {"RSTAR": grid["inner_radius"], "RMAX": grid["outer_radius"] / grid["inner_radius"],
              "VCORE": grid["inner_velocity"]}
    changed = [f"[{key}] = {number(key):.6g} (checkpoint grid: {value:.6g})"
               for key, value in actual.items()
               if number(key) is not None and not math.isclose(number(key), value, rel_tol=1e-6)]
    if not changed:
        return None
    return ("VADAT " + ", ".join(changed) + " differs from the radius/velocity grid in the checkpoint. "
            "A continuation keeps the checkpoint grid and ignores these controls; to rebuild the structure, "
            "copy *OUT to *_IN and run a fresh start.")


def checkpoint_grid_issue(model):
    """Return the ignored-controls message for the model's selected checkpoint, if any."""
    try:
        restart = inspect_restart(model)
        grid = restart["binary_health"].get("grid") if restart["mode"] == "continuation" else None
        return ignored_grid_controls((model / "VADAT").read_text(), grid) if grid else None
    except (OSError, ValueError, UnicodeError, KeyError, TypeError):
        return None  # Restart preflight reports unreadable or invalid checkpoints.


def observe_startup(restart, paths):
    """Report native fallback and iteration evidence without inventing certainty."""
    text = ""
    for path in paths:
        if path.is_file():
            with path.open(errors="replace") as handle:
                text += handle.read(256 * 1024) + "\n"
    if "Starting a new model." in text:
        return {"mode": "fresh", "evidence": "native fresh-start message"}
    counters = re.findall(r"Current great iteration count is\s+(\d+)", text)
    pointer = restart.get("pointer")
    if counters and pointer and int(counters[0]) == pointer["iterations"] + 1:
        return {"mode": "continuation", "evidence": "native iteration counter", "first_iteration": int(counters[0])}
    return {"mode": "unconfirmed", "evidence": "no explicit startup evidence in captured log prefix"}
