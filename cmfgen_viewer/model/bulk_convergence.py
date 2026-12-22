"""Convergence evidence that trace-level corrections cannot hide.

CMFGEN's largest correction is often set by levels of ions with negligible
populations, which keep changing by hundreds of percent while the structure
has settled. This module reads the quantities that do matter, read-only and
within bounded sizes: the temperature and electron-density corrections in
the solution arrays (STEQ_VALS), the ion fractions behind the largest
corrections and the temperature profile in recent checkpoint records
(SCRTEMP), and T/T(grey) at depth (GREY_SCL_FACOUT).
"""

from __future__ import annotations

import hashlib
import math
import re
import threading
from pathlib import Path

from .checkpoint_health import WORDS_PER_RECORD, read_words
from .checkpoint_state import inspect_restart
from .run_files import file_current_for_run

STEQ_TAIL_BYTES = 64 * 1024 * 1024
MAX_ARRAYS = 200
MAX_CHECKPOINT_RECORDS = 6
TRACE_FRACTION = 1.0e-6
# Levels holding less of their element do not count as significant populations.
SIGNIFICANT_SHARE = 1.0e-4
FINGERPRINT_BYTES = 64 * 1024
PAIRING_CHECKS = 3
MARKER = re.compile(rb"^\s*STEQ SOLUTION ARRAY\s*$", re.M)
ROW = re.compile(rb"^\s*(\d+)\(\s*(\d+)\)#([^\n]*)", re.M)

_LOCK = threading.Lock()
_SOLUTIONS: dict[str, dict] = {}
_CHECKPOINTS: dict[str, tuple] = {}
_EXTREMES: dict[tuple, tuple] = {}
_SIGNIFICANT: dict = {}


def model_layout(model: Path) -> dict | None:
    """Depth/variable counts and the variable -> ion map from the MODEL header."""
    try:
        with (Path(model) / "MODEL").open(errors="replace") as stream:
            header = stream.read(65536).split("\f", 1)[0]
    except OSError:
        return None
    counts = []
    for label in ("Number of depth points", "Total number of variables"):
        found = re.findall(r"^\s*(\d+)\s+!" + label + r"\s*$", header, re.M)
        if len(found) != 1:
            return None
        counts.append(int(found[0]))
    nd, nt = counts
    ions = []
    for line in header.splitlines():
        row = line.split()
        if len(row) < 12:
            continue
        try:
            ions.append({"name": row[0], "count": int(row[2]), "first": int(row[8]) - 1,
                         "species": int(row[9])})
        except ValueError:
            continue
    # Variables are numbered consecutively; each element's last ion is followed
    # by the single population of its next ionization stage.
    expected = 0
    for index, ion in enumerate(ions):
        if ion["first"] != expected or ion["count"] < 1:
            return None
        expected = ion["first"] + ion["count"]
        last_of_species = index == len(ions) - 1 or ions[index + 1]["species"] != ion["species"]
        ion["top"] = expected if last_of_species else None
        expected += 1 if last_of_species else 0
    if not ions or expected != nt - 2:
        return None
    return {"nd": nd, "nt": nt, "ions": ions}


def variable_name(layout: dict, variable: int) -> tuple[str, int | None]:
    """Name a 1-based solution variable: (ion or quantity, level within the ion)."""
    index = variable - 1
    if variable == layout["nt"]:
        return "T", None
    if variable == layout["nt"] - 1:
        return "Ne", None
    for ion in layout["ions"]:
        if ion["first"] <= index < ion["first"] + ion["count"]:
            return ion["name"], index - ion["first"] + 1
        if ion["top"] == index:
            return ion["name"] + " (next ion)", None
    return f"variable {variable}", None


def _parse_rows(segment: bytes, nd: int, nt: int) -> dict | None:
    """Temperature and electron-density changes (percent) of one solution array."""
    temperature, electrons = [None] * nd, [None] * nd
    wanted = re.compile(rb"^\s*(%d|%d)\(\s*(\d+)\)#([^\n]*)" % (nt - 1, nt), re.M)
    for match in wanted.finditer(segment):
        target = temperature if int(match[1]) == nt else electrons
        depth = int(match[2]) - 1
        for offset, token in enumerate(match[3].split()):
            if 0 <= depth + offset < nd:
                try:
                    # STEQ stores the negative fractional correction.
                    target[depth + offset] = -100.0 * float(token.replace(b"D", b"E"))
                except ValueError:
                    return None
    if None in temperature or None in electrons:
        return None
    if not all(math.isfinite(v) for v in (*temperature, *electrons)):
        return None
    return {"temperature": temperature, "electrons": electrons}


def _fingerprint(path: Path, end: int) -> str | None:
    """Digest of the bytes just before ``end``; detects rewrites of an appended file."""
    try:
        with path.open("rb") as stream:
            stream.seek(max(0, end - FINGERPRINT_BYTES))
            return hashlib.blake2b(stream.read(min(end, FINGERPRINT_BYTES)), digest_size=16).hexdigest()
    except OSError:
        return None


def _array_identity(segment: bytes) -> str:
    """Digest of an array's own rows, unchanged by whatever CMFGEN appends after it.

    The ``#`` rows belong to the solution array; the next iteration's STEQ
    ARRAY that follows uses other row markers.
    """
    rows = list(ROW.finditer(segment))
    return hashlib.blake2b(segment[rows[0].start():rows[-1].end()] if rows else b"", digest_size=16).hexdigest()


def solution_arrays(model: Path, nd: int, nt: int) -> dict:
    """Recent complete STEQ_VALS arrays, read incrementally from a bounded tail.

    Cached arrays are reused only while the file is unchanged or has grown by
    appending: the same inode, and the bytes before the previously read end
    unchanged. Any other change rereads the tail.
    """
    path = Path(model) / "STEQ_VALS"
    try:
        info = path.stat()
    except OSError:
        return {"arrays": [], "limited": False}
    key = str(path.resolve())
    identity = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)
    with _LOCK:
        state = _SOLUTIONS.get(key)
    if state is not None and (state["inode"] != info.st_ino or (state["nd"], state["nt"]) != (nd, nt)):
        state = None
    if state is not None and state["identity"] == identity:
        return {"arrays": list(state["arrays"]), "limited": state["limited"]}
    appended = (state is not None and info.st_size > state["identity"][1] and
                info.st_size - state["next"] <= STEQ_TAIL_BYTES and
                _fingerprint(path, state["identity"][1]) == state["fingerprint"])
    start = state["next"] if appended else max(0, info.st_size - STEQ_TAIL_BYTES)
    arrays = list(state["arrays"]) if appended else []
    limited = state["limited"] if appended else start > 0
    try:
        with path.open("rb") as stream:
            stream.seek(start)
            data = stream.read(info.st_size - start)
    except OSError:
        return {"arrays": [], "limited": False}
    positions = [match.start() for match in MARKER.finditer(data)]
    following = start + len(data)
    for number, position in enumerate(positions):
        end = positions[number + 1] if number + 1 < len(positions) else len(data)
        parsed = _parse_rows(data[position:end], nd, nt)
        if parsed is None:
            if number + 1 == len(positions):
                following = start + position  # Still being written; reread later.
            continue
        parsed["offsets"] = (start + position, start + end)
        # Identifies the array's content for caches that outlive a rewrite.
        parsed["digest"] = hashlib.blake2b(data[position:end], digest_size=16).hexdigest()
        parsed["identity"] = _array_identity(data[position:end])
        arrays.append(parsed)
    arrays = arrays[-MAX_ARRAYS:]
    with _LOCK:
        _SOLUTIONS[key] = {"inode": info.st_ino, "identity": identity, "nd": nd, "nt": nt, "next": following,
                           "fingerprint": _fingerprint(path, info.st_size), "arrays": arrays, "limited": limited}
        while len(_SOLUTIONS) > 8:
            _SOLUTIONS.pop(next(iter(_SOLUTIONS)))
    return {"arrays": list(arrays), "limited": limited}


def _array_extremes(model: Path, array: dict) -> tuple | None:
    """(largest increase %, its depths, largest decrease %, its depths) over all variables.

    SOLVEBA scans depth by depth and keeps the first strict maximum, while the
    file lists variables before depths and rounds values, so every depth
    holding the largest printed value is kept.
    """
    key = (array["digest"], array["offsets"])
    with _LOCK:
        if key in _EXTREMES:
            return _EXTREMES[key]
    try:
        with (Path(model) / "STEQ_VALS").open("rb") as stream:
            stream.seek(array["offsets"][0])
            segment = stream.read(array["offsets"][1] - array["offsets"][0])
    except OSError:
        return None
    increase, decrease = [0.0, set()], [0.0, set()]
    for match in ROW.finditer(segment):
        depth = int(match[2])
        for offset, token in enumerate(match[3].split()):
            try:
                change = -100.0 * float(token.replace(b"D", b"E"))
            except ValueError:
                return None
            for extreme, value in ((increase, change), (decrease, -change)):
                if value > extreme[0]:
                    extreme[0], extreme[1] = value, {depth + offset}
                elif value == extreme[0] and value > 0:
                    extreme[1].add(depth + offset)
    result = (increase[0], frozenset(increase[1]), decrease[0], frozenset(decrease[1]))
    with _LOCK:
        _EXTREMES[key] = result
        while len(_EXTREMES) > 64:
            _EXTREMES.pop(next(iter(_EXTREMES)))
    return result


def _printed_as(record: dict, extremes: tuple) -> bool:
    """Whether an iteration's printed largest increase/decrease (3 significant figures) is this array's."""
    compared = False
    for key, value, depths in (("maximum_increase", extremes[0], extremes[1]),
                               ("maximum_decrease", extremes[2], extremes[3])):
        printed = record.get(key + "_percent")
        if printed is None:
            continue
        compared = True
        if not math.isclose(float(printed), value, rel_tol=0.006, abs_tol=1e-6):
            return False
        if value > 0 and record.get(key + "_depth") not in depths:
            return False
    return compared


def _alignment_holds(model: Path, completed: list[dict], arrays: list[dict], lag: int) -> bool:
    """Whether the newest arrays are the printed iterations ``lag`` places before the newest."""
    checked = 0
    for back in range(1, PAIRING_CHECKS + 1):
        record_index, array_index = len(completed) - lag - back, len(arrays) - back
        if record_index < 0 or array_index < 0:
            break
        extremes = _array_extremes(model, arrays[array_index])
        if extremes is None or not _printed_as(completed[record_index], extremes):
            return False
        checked += 1
    return checked > 0


def _largest(values):
    depth, value = max(enumerate(values), key=lambda item: abs(item[1]))
    return abs(value), depth + 1


def bulk_steps(model: Path, records: list[dict], started_epoch: float | None, *,
               since_offset: int | None = None) -> dict:
    """Pair the latest run's completed iterations with their solution arrays.

    ``since_offset`` is the STEQ_VALS size when the run started (CMFGEN only
    appends to it); arrays written before it are then never paired.
    """
    model = Path(model)
    layout = model_layout(model)
    if layout is None:
        return {"available": False, "reason": "MODEL does not provide a recognizable variable layout."}
    if not file_current_for_run(model / "STEQ_VALS", started_epoch):
        return {"available": False, "reason": "STEQ_VALS is missing or predates the latest run."}
    completed = [r for r in records if "maximum_increase_percent" in r or "maximum_decrease_percent" in r]
    found = solution_arrays(model, layout["nd"], layout["nt"])
    arrays = found["arrays"]
    if since_offset is not None:
        try:
            if (model / "STEQ_VALS").stat().st_size < since_offset:
                return {"available": False, "reason": "STEQ_VALS was replaced during the run."}
        except OSError:
            return {"available": False, "reason": "STEQ_VALS is missing."}
        arrays = [array for array in arrays if array["offsets"][0] >= since_offset]
    if not completed or not arrays:
        return {"available": False, "reason": "No completed iteration with a readable solution array yet."}
    # CMFGEN prints an iteration's correction summary before writing its
    # solution array, so the newest array is either the newest completed
    # iteration or, while its array is being written, the one before. Check
    # both alignments against the newest arrays and accept only a unique one.
    holds = [lag for lag in (0, 1) if _alignment_holds(model, completed, arrays, lag)]
    if holds == [0, 1]:
        return {"available": False, "reason": "Successive iterations print the same largest corrections, so "
                "the newest solution arrays cannot be assigned yet."}
    if not holds:
        return {"available": False, "reason": "The newest solution array does not match a recorded iteration."}
    withheld = holds == [1]
    if withheld:
        completed = completed[:-1]
    paired = list(zip(completed[-len(arrays):], arrays[-len(completed):]))
    steps = []
    for record, array in paired:
        temperature, temperature_depth = _largest(array["temperature"])
        electrons, electron_depth = _largest(array["electrons"])
        mode = ("Lambda" if record.get("lambda_iteration") else
                "fixed T" if record.get("temperature_fixed") else "variable T")
        # A solve that held T fixed (at all depths or at some) leaves a zero
        # T correction there; T corrections at every depth mean the pairing
        # is wrong, so show nothing. A Lambda iteration alone may change T.
        if record.get("temperature_fixed") and min(abs(v) for v in array["temperature"]) > 1e-9:
            return {"available": False, "reason": "Solution arrays do not line up with the recorded iterations."}
        steps.append({"global_iteration": record["global_iteration"], "mode": mode,
                      "temperature_percent": temperature, "temperature_depth": temperature_depth,
                      "electron_percent": electrons, "electron_depth": electron_depth,
                      "array": array["identity"]})
    return {"available": True, "steps": steps, "layout": layout, "last_array": paired[-1][1],
            "limited": found["limited"] or len(paired) < len(completed), "pending_iteration": withheld}


def recorded_steps(value, limit: int = 5000) -> list[dict]:
    """Validated steps from a runner journal's ``structural_steps`` entry."""
    steps = value.get("steps") if isinstance(value, dict) else None
    result = []
    for step in steps[:limit] if isinstance(steps, list) else []:
        if not isinstance(step, dict) or type(step.get("global_iteration")) is not int:
            continue
        row = {"global_iteration": step["global_iteration"], "mode": str(step.get("mode", ""))[:20]}
        for key, depth in (("temperature_percent", "temperature_depth"), ("electron_percent", "electron_depth")):
            number = step.get(key)
            try:
                valid = type(number) in (int, float) and math.isfinite(number) and number >= 0
            except OverflowError:  # JSON integers can exceed any float.
                valid = False
            if not (valid and type(step.get(depth)) is int):
                break
            row[key], row[depth] = number, step[depth]
        else:
            identity = step.get("array")
            if isinstance(identity, str) and re.fullmatch(r"[0-9a-f]{32}", identity):
                row["array"] = identity
            result.append(row)
    return result


def _checkpoint_populations(model: Path, layout: dict, limit: int) -> dict | None:
    """Populations of the selected checkpoint and temperatures of recent records."""
    try:
        restart = inspect_restart(model)
    except (OSError, UnicodeError, ValueError, KeyError, TypeError):
        return None  # Incomplete or unreadable model files: no checkpoint evidence.
    health, pointer = restart.get("binary_health", {}), restart.get("pointer")
    if restart.get("mode") != "continuation" or not pointer or "byte_order" not in health:
        return None
    nd, nt = health["nd"], health["nt"]
    if (nd, nt) != (layout["nd"], layout["nt"]):
        return None
    try:
        info = (model / "SCRTEMP").stat()
    except OSError:
        return None
    key = str((model / "SCRTEMP").resolve())
    signature = (info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns, pointer["record"], limit)
    with _LOCK:
        cached = _CHECKPOINTS.get(key)
    if cached and cached[0] == signature:
        return cached[1]
    order = "<" if health["byte_order"] == "little" else ">"
    geometry = (3 * nd + WORDS_PER_RECORD - 1) // WORDS_PER_RECORD
    populations = (nd * nt + WORDS_PER_RECORD - 1) // WORDS_PER_RECORD
    temperatures, latest = [], None
    try:
        with (model / "SCRTEMP").open("rb") as stream:
            for record in range(max(1, pointer["record"] - limit + 1), pointer["record"] + 1):
                start = max(2, geometry) + (record - 1) * (populations + (geometry if pointer["writes_rvsig"] else 0))
                values = list(read_words(stream, start + (geometry if pointer["writes_rvsig"] else 0), nd * nt, order))
                temperatures.append({"record": record,
                                     "temperature": [1.0e4 * values[d * nt + nt - 1] for d in range(nd)]})
                latest = values
    except (OSError, ValueError):
        return None
    result = {"record": pointer["record"], "temperatures": temperatures, "populations": latest, "nt": nt,
              "signature": signature}
    with _LOCK:
        _CHECKPOINTS[key] = (signature, result)
        while len(_CHECKPOINTS) > 8:
            _CHECKPOINTS.pop(next(iter(_CHECKPOINTS)))
    return result


def checkpoint_temperatures(model: Path, limit: int = MAX_CHECKPOINT_RECORDS) -> list[dict]:
    """Temperature profiles (K) of the most recent checkpoint records."""
    layout = model_layout(Path(model))
    state = _checkpoint_populations(Path(model), layout, limit) if layout else None
    return state["temperatures"] if state else []


def dominant_corrections(model: Path, bulk: dict, count: int = 5) -> list[dict]:
    """The largest corrections of the latest solution array, with their ion fractions."""
    model = Path(model)
    layout, array = bulk.get("layout"), bulk.get("last_array")
    if not layout or not array:
        return []
    nt = layout["nt"]
    try:
        with (model / "STEQ_VALS").open("rb") as stream:
            stream.seek(array["offsets"][0])
            segment = stream.read(array["offsets"][1] - array["offsets"][0])
    except OSError:
        return []
    largest = []
    for match in ROW.finditer(segment):
        variable, depth = int(match[1]), int(match[2]) - 1
        if variable >= nt - 1:
            continue
        for offset, token in enumerate(match[3].split()):
            try:
                change = -100.0 * float(token.replace(b"D", b"E"))
            except ValueError:
                return []
            if math.isfinite(change) and change != 0:
                largest.append((abs(change), variable, depth + offset + 1, change))
    largest.sort(reverse=True)
    state = _checkpoint_populations(model, layout, MAX_CHECKPOINT_RECORDS)
    populations = state["populations"] if state else None
    entries, seen = [], set()
    for _, variable, depth, change in largest:
        name, level = variable_name(layout, variable)
        if name in seen:
            continue  # The largest correction of each ion.
        seen.add(name)
        entry = {"ion": name, "level": level, "depth": depth, "change_percent": change,
                 "fraction": None, "trace": None}
        if populations is not None:
            entry["fraction"] = _ion_fraction(layout, populations, variable, depth)
            entry["trace"] = entry["fraction"] is not None and entry["fraction"] < TRACE_FRACTION
        entries.append(entry)
        if len(entries) == count:
            break
    return entries


def significant_correction(model: Path, bulk: dict, share: float = SIGNIFICANT_SHARE) -> dict | None:
    """The largest correction of the latest solution array among non-trace levels.

    A level counts when its population is at least ``share`` of its element's
    at that depth, from the selected checkpoint. Electron density and
    temperature are reported separately.
    """
    extremes = significant_extremes(model, bulk, share)
    found = [entry for entry in (extremes or {}).values() if entry]
    return max(found, key=lambda entry: abs(entry["change_percent"])) if found else None


def significant_extremes(model: Path, bulk: dict, share: float = SIGNIFICANT_SHARE) -> dict | None:
    """The largest increase and the largest decrease among non-trace levels, over all depths.

    Returns ``{"increase": entry or None, "decrease": entry or None}``, or None
    without a paired solution array and checkpoint populations.
    """
    model = Path(model)
    layout, array = bulk.get("layout"), bulk.get("last_array")
    if not layout or not array:
        return None
    state = _checkpoint_populations(model, layout, MAX_CHECKPOINT_RECORDS)
    if not state or not state["populations"]:
        return None
    populations, nt, nd = state["populations"], layout["nt"], layout["nd"]
    # The checkpoint's file identity (inode, size, times, record) covers in-place rewrites.
    key = (str(model.resolve()), array["digest"], array["offsets"], state["signature"], share)
    with _LOCK:
        if key in _SIGNIFICANT:
            return _SIGNIFICANT[key]
    try:
        with (model / "STEQ_VALS").open("rb") as stream:
            stream.seek(array["offsets"][0])
            segment = stream.read(array["offsets"][1] - array["offsets"][0])
    except OSError:
        return None
    owners = {}
    for ion in layout["ions"]:
        for index in range(ion["first"], ion["first"] + ion["count"]):
            owners[index] = ion["species"]
        if ion["top"] is not None:
            owners[ion["top"]] = ion["species"]
    members = {}
    for index, species in owners.items():
        members.setdefault(species, []).append(index)
    totals = {}
    best = {"increase": None, "decrease": None}
    for match in ROW.finditer(segment):
        variable, first = int(match[1]), int(match[2]) - 1
        species = owners.get(variable - 1)
        if variable >= nt - 1 or species is None:
            continue
        for offset, token in enumerate(match[3].split()):
            depth = first + offset
            if depth >= nd:
                continue
            try:
                change = -100.0 * float(token.replace(b"D", b"E"))
            except ValueError:
                return None
            direction = "increase" if change > 0 else "decrease"
            current = best[direction]
            if not math.isfinite(change) or change == 0 or (
                    current and abs(change) <= abs(current["change_percent"])):
                continue
            if (species, depth) not in totals:
                totals[species, depth] = sum(populations[depth * nt + index] for index in members[species])
            total, level = totals[species, depth], populations[depth * nt + variable - 1]
            if total > 0 and math.isfinite(level) and level / total >= share:
                name, number = variable_name(layout, variable)
                best[direction] = {"ion": name, "level": number, "depth": depth + 1, "change_percent": change,
                                   "share": level / total}
    with _LOCK:
        _SIGNIFICANT[key] = best
        while len(_SIGNIFICANT) > 16:
            _SIGNIFICANT.pop(next(iter(_SIGNIFICANT)))
    return best


def _ion_fraction(layout: dict, populations: list[float], variable: int, depth: int) -> float | None:
    """Population fraction of the variable's ion within its element at one depth."""
    nt, index = layout["nt"], variable - 1
    row = populations[(depth - 1) * nt:depth * nt]
    owner = next((ion for ion in layout["ions"]
                  if ion["first"] <= index < ion["first"] + ion["count"] or ion["top"] == index), None)
    if owner is None:
        return None
    members = [ion for ion in layout["ions"] if ion["species"] == owner["species"]]
    total = sum(sum(row[ion["first"]:ion["first"] + ion["count"]]) for ion in members)
    total += sum(row[ion["top"]] for ion in members if ion["top"] is not None)
    if owner["top"] == index:
        part = row[index]
    else:
        part = sum(row[owner["first"]:owner["first"] + owner["count"]])
    if not (math.isfinite(total) and total > 0 and math.isfinite(part)):
        return None
    return part / total


def grey_ratios(model: Path, started_epoch: float | None) -> list[tuple[float, float]]:
    """(log tau(Ross), T/T(grey)) pairs from a GREY_SCL_FACOUT written by the latest run."""
    path = Path(model) / "GREY_SCL_FACOUT"
    if not file_current_for_run(path, started_epoch):
        return []
    try:
        lines = [line for line in path.read_text(errors="replace").splitlines()
                 if line.strip() and not line.lstrip().startswith("!")]
        count = int(lines[0].split()[0])
        pairs = []
        for line in lines[1:count + 1]:
            fields = line.split()
            log_tau, ratio = float(fields[0].replace("D", "E")), float(fields[1].replace("D", "E"))
            if math.isfinite(log_tau) and math.isfinite(ratio):
                pairs.append((log_tau, ratio))
    except (OSError, ValueError, IndexError):
        return []
    return pairs
