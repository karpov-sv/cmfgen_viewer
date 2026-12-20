"""Invocation-specific numerical evidence for the optional main-stage controller.

Decisions use raw corrections, never small applied steps alone. No binary
checkpoint layout or atomic-model semantics are assumed here.
"""
from pathlib import Path
from array import array
from collections import deque
import math
import re

from ...model.control_files import control_occurrences
from ...model.convergence import ITERATION_RE, SOLVER_CHANGE_RE, correction_summary, parse_iteration_records, parse_run_started_epoch, run_segments
from ...model.run_files import read_limited_tail
from ...model.quality import inspect_quality
from ..native_diagnostics import latest_main_log
from ...formats.tokens import parse_float_token
from ...core.errors import RunnerError
from ...core.file_snapshot import snapshot
from ...model.checkpoint_state import inspect_restart
from ...model.validation import validate_rvtj_core
from ...core.file_io import read_tail
from ...model.editor import model_inputs_modified_since_solution
from .moment_diagnostics import negative_moment_intensities


def control_value(model, filename, key, default=None, *, exact_key=False):
    path = model / filename
    if not path.exists():
        return default
    if path.stat().st_size > 1024 * 1024:
        raise RunnerError(f"Oversized control file: {filename}")
    rows = control_occurrences(path.read_text()).get(key.upper(), [])
    if len(rows) > 1:
        raise RunnerError(f"Ambiguous [{key}] in {filename}")
    if exact_key and rows and rows[0]['source_key'] != key:
        return default  # Native RD_STORE compares case-sensitive key strings.
    return rows[0]['value'] if rows else default


def number(model, filename, key, default=None):
    value = control_value(model, filename, key)
    if value is None:
        return default
    parsed = parse_float_token(str(value))
    if parsed is None or not math.isfinite(parsed):
        raise RunnerError(f"Invalid numeric [{key}] in {filename}")
    return parsed


def temperatures(model):
    """Read the small temperature vector, without requiring a plot/parser payload."""
    path = model / 'RVTJ'
    if not path.is_file():
        return []
    values, active = [], False
    with path.open() as stream:
        for line in stream:
            if re.match(r'^\s*Temperature(?:\s.*)?$', line, re.I):
                active = True
                continue
            if active and line.strip():
                row = [parse_float_token(t) for t in line.split()]
                if not row or any(v is None for v in row):
                    break
                values.extend(row)
    return values


def correction_counts(model):
    path = model / 'CORRECTION_SUM'
    if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise RunnerError('Missing or oversized CORRECTION_SUM')
    lines = path.read_text().splitlines()
    nt = next((int(m[1]) for l in lines if (m := re.search(r'\bNT\s*=\s*(\d+)', l))), None)
    header = next((i for i, l in enumerate(lines) if l.split()[:1] == ['Depth']), None)
    if nt is None or nt < 1 or header is None:
        raise RunnerError('Unrecognized CORRECTION_SUM header')
    labels = lines[header].split()[1:]
    thresholds = [parse_float_token(label.removesuffix('%')) for label in labels]
    if (not thresholds or any(t is None or not math.isfinite(t) or t <= 0 for t in thresholds)
            or thresholds != sorted(set(thresholds), reverse=True)):
        raise RunnerError('Invalid CORRECTION_SUM thresholds')
    rows = []
    for line in lines[header + 1:]:
        tokens = line.split()
        if not tokens:
            continue
        if len(tokens) != len(labels) + 1 or not all(t.isdigit() for t in tokens):
            raise RunnerError('Incomplete or malformed CORRECTION_SUM')
        row = list(map(int, tokens))
        if any(c < 0 or c > nt for c in row[1:]) or row[1:] != sorted(row[1:]):
            raise RunnerError('Invalid CORRECTION_SUM counts')
        rows.append(row)
    nd = number(model, 'MODEL_SPEC', 'ND')
    if nd is None or [r[0] for r in rows] != list(range(1, int(nd) + 1)):
        raise RunnerError('Incomplete CORRECTION_SUM depth grid')
    return {'nt': nt, 'nd': int(nd), 'totals': {label: sum(r[i+1] for r in rows)
                                             for i, label in enumerate(labels)}}


_SOLUTION_LOG_LIMIT = 128 * 1024**2
_SOLUTION_TRANSITIONS = ('hydro_revisions', 'ng_accelerations', 'checkpoint_updates', 'source_changed')


def raw_temperature_steps(path, offset, nt, nd, *, end=None, expected=None, keep=8):
    """Stream only new solution sections; bound work for pathological huge logs."""
    if not path.is_file():
        return []
    size = path.stat().st_size
    if expected is not None and (type(end) is not int or not 0 <= offset < end <= size):
        return []
    end = size if end is None else end
    offset = offset if offset <= size else 0
    start = max(offset, end - _SOLUTION_LOG_LIMIT)
    result = deque(maxlen=keep)
    current = None
    completed = 0
    prefix = str(nt).encode() + b'('
    with path.open('rb') as stream:
        if start:
            stream.seek(start - 1)
            if stream.read(1) != b'\n':
                if expected is not None:
                    return []
                stream.readline(end - start)
        position = stream.tell()
        while position < end:
            line = stream.readline(end - position)
            if not line or (expected is not None and not line.endswith(b'\n')):
                return []
            position += len(line)
            if line.strip() == b'STEQ SOLUTION ARRAY':
                if expected is not None and current is not None:
                    return []
                current = [None] * nd
            elif (current is not None or expected is not None) and line.lstrip().startswith(prefix):
                m = re.match(rb'\s*\d+\(\s*(\d+)\)#\s*(.*)', line)
                if not m:
                    continue
                if current is None:
                    return []
                index = int(m[1]) - 1
                values = [parse_float_token(t.decode()) for t in m[2].split()]
                if (index < 0 or not values or index + len(values) > nd or
                        any(v is None or not math.isfinite(v) for v in values) or
                        (expected is not None and any(v is not None for v in current[index:index+len(values)]))):
                    if expected is not None:
                        return []
                    current = None
                    continue
                current[index:index+len(values)] = [-100 * v for v in values]
                if all(v is not None for v in current):
                    result.append(current)
                    completed += 1
                    current = None
    if expected is not None and (current is not None or completed != expected):
        return []
    return list(result)


def _population_solutions(path, start, end, nt, nd, *, expected=None, keep=3):
    """Keep only the trailing arrays and check a bounded batch's solve count."""
    if nt < 3 or nd < 1 or nt * nd > 2_000_000:
        return None
    recent = deque(maxlen=keep)
    current = seen = None
    count = completed = 0
    pattern = re.compile(rb'\s*(\d+)\(\s*(\d+)\)#\s*(.*)')
    with path.open('rb') as stream:
        if start:
            stream.seek(start - 1)
            if stream.read(1) != b'\n':
                if expected is not None:
                    return None
                stream.readline(end - start)
        position = stream.tell()
        while position < end:
            line = stream.readline(end - position)
            if not line or (expected is not None and not line.endswith(b'\n')):
                return None
            position += len(line)
            if line.strip() == b'STEQ SOLUTION ARRAY':
                if current is not None:
                    if expected is not None:
                        return None
                    recent.clear()
                current = array('d', [0.0]) * (nt * nd)
                seen = bytearray(nt * nd)
                count = 0
            elif (current is not None or expected is not None) and (match := pattern.fullmatch(line.rstrip(b'\r\n'))):
                if current is None:
                    return None
                variable, depth = int(match[1]), int(match[2])
                values = [parse_float_token(t.decode('ascii', errors='replace')) for t in match[3].split()]
                index = (variable - 1) * nd + depth - 1
                if (not 1 <= variable <= nt or not 1 <= depth <= nd or not values or
                        depth - 1 + len(values) > nd or any(seen[index:index+len(values)]) or
                        any(v is None or not math.isfinite(v) for v in values)):
                    if expected is not None:
                        return None
                    current = None
                    recent.clear()
                else:
                    current[index:index+len(values)] = array('d', [-100*v for v in values])
                    seen[index:index+len(values)] = bytes([1]) * len(values)
                    count += len(values)
                    if count == nt * nd:
                        recent.append(current)
                        completed += 1
                        current = None
    if current is not None or (expected is not None and completed != expected):
        return None
    return recent


def _measure_population_cycle(recent, nt, nd, epsilon):
    if not recent or len(recent) != 3:
        return None
    maxima = [max(abs(v) for v in row) for row in recent]
    if max(maxima) > 1.0:
        return None  # Only the small-correction tail has an established remedy.
    affected = []
    for i, (a, b, c) in enumerate(zip(*recent)):
        if i >= (nt - 2) * nd:  # Ne and T have separate diagnostics.
            break
        if (a*b < 0 and b*c < 0 and abs(c) >= epsilon and
                min(abs(a), abs(b)) >= .1*epsilon and abs(c) >= .8*abs(a)):
            affected.append(i % nd + 1)
    if not affected:
        return None
    return {'coordinates': len(affected), 'depth_start': min(affected),
            'depth_end': max(affected), 'raw_maxima_percent': maxima,
            'complete_solution_arrays': 3}


def population_cycle(path, offset, nt, nd, epsilon):
    """Measure repeated small raw population sign reversals within an invocation."""
    if not path.is_file():
        return None
    size = path.stat().st_size
    if not 0 <= offset < size:
        return None
    start = max(offset, size - _SOLUTION_LOG_LIMIT)
    recent = _population_solutions(path, start, size, nt, nd)
    return _measure_population_cycle(recent, nt, nd, epsilon)


def recent_accepted_batches(evidence, history, *, limit):
    """Return successive accepted batches ending at the selected checkpoint."""
    counts = evidence.get('counts', {})
    grid = counts.get('nt'), counts.get('nd')
    if None in grid:
        return []
    batches = []
    checkpoint = evidence.get('checkpoint')
    for batch in (evidence, *reversed(history[-limit:])):
        if batches and batch is evidence:
            continue
        rows = batch.get('records', [])
        counters = [row.get('global_iteration') for row in rows]
        if (type(checkpoint) is not int or not counters or
                counters != list(range(checkpoint-len(counters)+1, checkpoint+1)) or
                batch.get('checkpoint') != checkpoint or
                any(batch.get(key) for key in _SOLUTION_TRANSITIONS) or
                tuple(batch.get('counts', {}).get(key) for key in ('nt', 'nd')) != grid):
            break
        batches.append(batch)
        checkpoint -= len(counters)
        if len(batches) == limit:
            break
    return batches[::-1]


def is_full_solve(record):
    return not record.get('lambda_iteration') and not record.get('temperature_fixed')


def recent_full_solves(batches, *, limit):
    """Take a consecutive suffix that never crosses a native fallback."""
    rows = []
    for batch in reversed(batches):
        for row in reversed(batch['records']):
            if len(rows) == limit or not is_full_solve(row):
                return rows[::-1]
            rows.append(row)
    return rows[::-1]


def recent_solution_batches(evidence, history):
    """Select up to three adjacent accepted solve batches on the current grid."""
    counts = evidence['counts']

    def batch(entry, end=None):
        return {'counts': {'nd': counts['nd'], 'nt': counts['nt']}, 'records': entry['records'],
                'solution_start_offset': entry.get('solution_start_offset'),
                'solution_end_offset': entry.get('solution_end_offset') or end}

    batches = [batch(evidence)]
    first = evidence['records'][0]['global_iteration']
    for previous in reversed(history[-3:]):
        rows = previous.get('records', [])
        if rows and rows[0]['global_iteration'] == first:
            continue  # The latest batch is also in the accepted trend history.
        start = batches[0]['solution_start_offset']
        offset = previous.get('solution_start_offset')
        end = previous.get('solution_end_offset') or start
        if (not rows or rows[-1]['global_iteration'] != first-1 or
                any(previous.get(k) for k in _SOLUTION_TRANSITIONS) or
                any(previous.get('counts', {}).get(k) != counts[k] for k in ('nd', 'nt')) or
                type(offset) is not int or type(start) is not int or type(end) is not int or
                not 0 <= offset < end <= start):
            break
        batches.insert(0, batch(previous, end))
        first = rows[0]['global_iteration']
        if len(batches) == 3:
            break
    return batches


def recent_population_cycle(model, evidence, history):
    """Bind the final three fresh full solves to raw arrays in accepted batches."""
    if not evidence.get('records') or any(evidence.get(k) for k in _SOLUTION_TRANSITIONS):
        return None, []
    path = model/'STEQ_VALS'
    if not path.is_file():
        return None, []
    end = size = path.stat().st_size
    nt, nd = (evidence['counts'][key] for key in ('nt', 'nd'))
    records, used = [], []
    for batch in reversed(recent_solution_batches(evidence, history)):
        start = batch['solution_start_offset']
        if (type(start) is not int or batch['solution_end_offset'] != end or
                not max(0, size - _SOLUTION_LOG_LIMIT) <= start < end):
            return None, []
        rows = batch['records']
        take = min(3-len(records), len(rows))
        records[:0] = rows[-take:]
        used.append((start, end, len(rows), take))
        end = start
        if len(records) == 3:
            break
    checkpoint = evidence['checkpoint']
    iterations = [r['global_iteration'] for r in records]
    if (iterations != list(range(checkpoint-2, checkpoint+1)) or
            any(not r.get('ba_computed') or r.get('lambda_iteration') or
                r.get('temperature_fixed') for r in records)):
        return None, []
    recent = []
    for start, end, expected, take in reversed(used):
        solutions = _population_solutions(path, start, end, nt, nd, expected=expected, keep=take)
        if not solutions:
            return None, []
        recent.extend(solutions)
    cycle = _measure_population_cycle(recent, nt, nd, evidence['epsilon_percent'])
    if cycle:
        cycle.update(iterations=iterations, accepted_batches=len(used))
    return cycle, records


def ng_accelerations(text):
    """Return solved counters followed by explicit successful native Ng steps.

    CMFGEN saves another checkpoint and increments MAIN_COUNTER for Ng,
    without printing another radiation-iteration header. Failed attempts and
    unexplained counter gaps must not be interpreted as successful steps.
    """
    result, current, solved = [], None, False
    for line in text.splitlines():
        match = ITERATION_RE.search(line)
        if match:
            current, solved = int(match[1]), False
        match = SOLVER_CHANGE_RE.search(line)
        if match:
            value = parse_float_token(match[1])
            solved = value is not None and math.isfinite(value)
        if re.fullmatch(r'\s*NG Acceleration performed using NG_BAND=\s*\d+\s*', line):
            if current is None or not solved or current in result:
                raise RunnerError('Ambiguous native Ng completion evidence')
            result.append(current)
    return result


def assess(model, run, before, solution_offset, requested, *, hydro_revisions=(), checkpoint_events=()):
    """Reject stale or ambiguous evidence rather than declaring success."""
    for name in ('OUTGEN', 'CORRECTION_SUM', 'RVTJ'):
        if snapshot(model / name) == before.get(name):
            raise RunnerError(f'{name} was not refreshed by this attempt')
    from datetime import datetime
    started = datetime.fromisoformat(run['started_at']).timestamp()
    return _assess_outputs(model, solution_offset, requested, hydro_revisions, started,
                           checkpoint_events=checkpoint_events, before=before)


def _assess_outputs(model, solution_offset, requested, hydro_revisions, started, *, checkpoint_events=(), before=None):
    validate_rvtj_core(model / 'RVTJ', model / 'MODEL_SPEC', finite_all=True)
    restart = inspect_restart(model)
    if restart['mode'] != 'continuation' or restart['errors']:
        raise RunnerError('No usable continuation checkpoint after the attempt')
    text = latest_main_log(read_tail(model / 'OUTGEN', 32 * 1024 * 1024))
    records = parse_iteration_records(text)
    if not records:
        raise RunnerError('No native iteration evidence; refusing an automatic restart')
    counters = [r['global_iteration'] for r in records]
    ng = ng_accelerations(text)
    extra = {}
    for event in checkpoint_events:
        counter = event['after_iteration']
        extra[counter] = extra.get(counter, 0)+1
    adjusted_counters = set(hydro_revisions) | set(ng) | set(extra)

    def saved_counter(counter):
        return counter + (counter in hydro_revisions) + (counter in ng) + extra.get(counter, 0)

    expected = [saved_counter(a) + 1 for a in counters[:-1]]
    if (counters[1:] != expected or adjusted_counters - set(counters) or
            restart['pointer']['iterations'] != saved_counter(counters[-1])):
        raise RunnerError('Saved checkpoint and completed solver iterations do not agree')
    full = [r for r in records if not r.get('lambda_iteration') and not r.get('temperature_fixed')]
    eps = number(model, 'VADAT', 'EPS_TERM')
    if eps is None or eps <= 0:
        raise RunnerError('Automatic convergence requires a positive explicit [EPS_TERM]')
    counts = correction_counts(model)
    steps = (raw_temperature_steps(model / 'STEQ_VALS', solution_offset, counts['nt'], counts['nd'])
             if solution_offset is not None else [])
    # Match only complete printed vectors to the corresponding final records.
    thermal = []
    for record, vector in zip(records[-len(steps):] if steps else [], steps):
        if not record.get('lambda_iteration') and not record.get('temperature_fixed'):
            thermal.append(vector)
    def converged(r):
        values = [r.get(k) for k in ('solver_maximum_change', 'maximum_increase_percent', 'maximum_decrease_percent')]
        return all(v is not None and math.isfinite(v) and abs(v) < eps for v in values)
    candidate = (len(records) >= 2 and all(not r.get('lambda_iteration') and
                 not r.get('temperature_fixed') and converged(r) for r in records[-2:]))
    candidate = candidate and all(total == 0 for label, total in counts['totals'].items()
                                  if float(label.removesuffix('%')) >= eps)
    candidate = candidate and not any(r['global_iteration'] in adjusted_counters
                                      for r in records[-2:])
    quality = inspect_quality(model, records, text, started, requested,
                              correction_summary(model, started))
    moment_repairs = negative_moment_intensities(
        model, before or {}, started, records[-1]['global_iteration'])
    return {'records': records, 'full_iterations': len(full), 'iterations': len(records),
            'checkpoint': restart['pointer']['iterations'], 'hydro_revisions': list(hydro_revisions),
            'ng_accelerations': ng, 'checkpoint_updates': list(checkpoint_events),
            'epsilon_percent': eps,
            'candidate': candidate, 'fresh_verified': candidate and all(r.get('ba_computed') for r in records[-2:]),
            'population_cycle': (population_cycle(model/'STEQ_VALS', solution_offset, counts['nt'], counts['nd'], eps)
                                 if solution_offset is not None and len(records) >= 3 and
                                 all(r in full for r in records[-3:]) and not adjusted_counters else None),
            'counts': counts, 'raw_temperature_steps': thermal, 'temperatures': temperatures(model),
            'solution_start_offset': solution_offset,
            'solution_end_offset': ((model/'STEQ_VALS').stat().st_size
                                    if solution_offset is not None and (model/'STEQ_VALS').is_file() else None),
            'moment_intensity_repairs': moment_repairs,
            'quality': quality}


def recent_temperature_steps(model, batches, *, limit=5):
    """Bind the final full temperature requests to their exact raw log ranges."""
    path = model/'STEQ_VALS'
    if not batches or not path.is_file():
        return []
    nd, nt = (batches[-1]['counts'][key] for key in ('nd', 'nt'))
    end = size = path.stat().st_size
    result = []
    for batch in reversed(batches):
        start = batch.get('solution_start_offset')
        if (type(start) is not int or
                not max(0, size - _SOLUTION_LOG_LIMIT) <= start < end or
                batch.get('solution_end_offset', end) != end):
            break
        rows = batch['records']
        full = recent_full_solves([batch], limit=limit-len(result))
        if not full:
            break
        vectors = raw_temperature_steps(path, start, nt, nd, end=end, expected=len(rows), keep=len(full))
        if len(vectors) != len(full):
            break
        result[:0] = [(row['global_iteration'], vector) for row, vector in zip(full, vectors)]
        if len(result) == limit or len(full) < len(rows):
            break
        end = start
    return result


def temperature_cycle(model, evidence, history, *, raw_only=False):
    batches = recent_accepted_batches(evidence, history, limit=5)
    if not batches:
        return None
    measured = recent_temperature_steps(model, batches)
    nd = evidence['counts']['nd']
    if len(measured) >= 3:
        iterations, vectors = zip(*measured)
        region = _oscillating_depths(vectors, nd, evidence['epsilon_percent'], localized_only=True)
        if region:
            start, end = region
            return {'oscillating_depths': region, 'temperature_iterations': list(iterations),
                    'raw_temperature_peak_percent': max(abs(v) for v in vectors[-1][start-1:end])}
    elif (not raw_only and len(batches) >= 4 and
          all(is_full_solve(row) for batch in batches[-4:] for row in batch['records'])):
        profiles = [e.get('temperatures', []) for e in batches[-4:]]
        if all(len(row) == nd and all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0
                                      for v in row) for row in profiles):
            vectors = [[100*(b/a-1) for a,b in zip(prev, cur)]
                       for prev, cur in zip(profiles, profiles[1:])]
            region = _oscillating_depths(vectors, nd, evidence['epsilon_percent'], localized_only=True)
            if region:
                return {'oscillating_depths': region}
    return None


def oscillating_region(evidence, history, *, localized_only=True):
    """Locate a persistent cycle, excluding already shrinking modes."""
    nd = evidence['counts']['nd']
    vectors = evidence['raw_temperature_steps'][-5:]
    if len(vectors) < 3:
        profiles = [e['temperatures'] for e in history[-4:]]
        if len(profiles) >= 4 and all(len(t) == nd for t in profiles):
            vectors = [[100*(b/a-1) for a,b in zip(prev, cur)]
                       for prev,cur in zip(profiles, profiles[1:])]
    return _oscillating_depths(vectors, nd, evidence['epsilon_percent'], localized_only=localized_only)


def _oscillating_depths(vectors, nd, epsilon, *, localized_only):
    affected = []
    if len(vectors) >= 3:
        for depth in range(nd):
            values = [v[depth] for v in vectors]
            flips = sum(a*b < 0 for a,b in zip(values, values[1:]))
            if (flips >= 2 and min(abs(v) for v in values[-3:]) > max(epsilon, 0.05)
                    and abs(values[-1]) >= 0.6 * abs(values[0])):
                affected.append(depth+1)
    if affected and (not localized_only or max(affected)-min(affected)+1 <= max(1, nd//3)):
        return [min(affected), max(affected)]
    return None


def recovery_action(run):
    """Whitelisted post-exit recovery; generic crashes never imply cache corruption."""
    text = '\n'.join(str(p.get('diagnostic_tail', '')) for p in run.get('passes', []))
    if re.search(r'incorrect reading of EDDFACTOR\b', text, re.I):
        return 'radiation_cache'
    # OPEN_RW_EDDFACTOR stops when EDDFACTOR_INFO was written for another grid.
    if re.search(r'Error with EDDFACTOR_INFO\s+Incompatible number of depth points', text, re.I):
        return 'radiation_cache'
    return None


def assess_existing(model):
    """Timestamp-screened historical evidence, never invocation/acceptance proof."""
    text, _ = read_limited_tail(model/'OUTGEN', 32 * 1024**2)
    runs = run_segments(text)
    started = parse_run_started_epoch(runs[-1][0]) if runs else None
    if started is None or started > (model/'OUTGEN').stat().st_mtime + 2:
        raise RunnerError('No reliable latest native start timestamp; numerical policy checks need more provenance')
    for name in ('RVTJ', 'CORRECTION_SUM', 'MOD_SUM'):
        path = model/name
        if not path.is_file() or path.stat().st_mtime + 2 < started:
            raise RunnerError(f'{name} is missing or predates the latest native start')
    with (model/'MOD_SUM').open(errors='replace') as handle:
        if 'Model Finalized on:' not in handle.read(16384):
            raise RunnerError('MOD_SUM does not establish a completed run')
    if model_inputs_modified_since_solution(model):
        raise RunnerError('Inputs were edited after the solution; review historical evidence manually')
    anchor = max((model/name).stat().st_mtime for name in ('OUTGEN', 'MOD_SUM', 'RVTJ'))
    controls = ['VADAT', 'MODEL_SPEC', 'ADJUST_CORRECTIONS', 'RVSIG_COL', 'HYDRO_DEFAULTS']
    controls += [p.name for p in model.glob('*_IN')]
    if any((model/name).is_file() and (model/name).stat().st_mtime > anchor+2 for name in controls):
        raise RunnerError('A current input is newer than the saved solution')
    evidence = _assess_outputs(model, None, 0, revisions(runs[-1][1]), started)
    evidence['fresh_verified'] = False  # Historical evidence cannot certify an independent verification phase.
    return evidence


def convergence_status(evidence, *, historical=False):
    """Describe numerical evidence independently of physical-quality warnings."""
    records = evidence['records'][-2:]
    eps = evidence['epsilon_percent']
    # Native termination uses the ranked SOLVEBA metric. Report that criterion
    # separately from the controller's stricter two-step raw acceptance rule.
    native = len(records) == 2 and all(
        not r.get('lambda_iteration') and not r.get('temperature_fixed') and
        r['global_iteration'] not in evidence.get('hydro_revisions', []) and
        r['global_iteration'] not in evidence.get('ng_accelerations', []) and
        r['global_iteration'] not in {e['after_iteration'] for e in evidence.get('checkpoint_updates', [])} and
        r.get('solver_maximum_change') is not None and
        math.isfinite(r['solver_maximum_change']) and abs(r['solver_maximum_change']) < eps
        for r in records)
    latest_raw = bool(records) and all(
        records[-1].get(k) is not None and math.isfinite(records[-1][k]) and abs(records[-1][k]) < eps
        for k in ('maximum_increase_percent', 'maximum_decrease_percent'))
    counts_ok = all(total == 0 for label, total in evidence['counts']['totals'].items()
                    if float(label.removesuffix('%')) >= eps)
    candidate = native and latest_raw and counts_ok
    fresh = all(r.get('ba_computed') for r in records)
    if candidate and fresh:
        status, label = 'converged', 'Numerically converged (native criterion) — fresh Jacobians'
    elif candidate:
        status, label = 'candidate', 'Convergence candidate — fresh-Jacobian verification needed'
    else:
        status, label = 'not_converged', 'Numerical convergence not reached'
    detail = (f"Final two full steps evaluated against the native ranked tolerance and the latest raw corrections checked against EPS_TERM={evidence['epsilon_percent']:g}%; "
              f"saved checkpoint {evidence['checkpoint']}.")
    if historical:
        detail += ' Based on timestamp-screened saved outputs; the original invocation and independent verification phase are unconfirmed.'
    detail += ' Physical-quality warnings are assessed separately.'
    return {'status': status, 'label': label, 'detail': detail}


def assess_initialization(model, result, before):
    """A zero-iteration native test establishes a seed, never numerical progress."""
    from ..checkpoint_physics import checkpoint_physics
    if (result.get('stage') != 'test' or result.get('status') != 'tested' or
            (result.get('initialization') or {}).get('method') != 'LTE' or
            not (result.get('initialization') or {}).get('opacity_seed')):
        raise RunnerError('Unconfirmed zero-iteration LTE opacity seed')
    text = latest_main_log(read_tail(model/'OUTGEN', 32*1024**2))
    observed = (result.get('passes') or [{}])[-1].get('startup_observed', {})
    if (observed.get('mode') != 'fresh' or 'LTE assumed for departure coefficients.' not in text or
            'LTE charge consistency:' not in text):
        raise RunnerError('Initialization-only recovery did not confirm native LTE population initialization')
    if parse_iteration_records(text):
        raise RunnerError('Initialization-only recovery unexpectedly performed radiation iterations')
    if snapshot(model/'RVTJ') == before.get('RVTJ'):
        raise RunnerError('Initialization-only recovery did not refresh its atmosphere')
    validate_rvtj_core(model/'RVTJ', model/'MODEL_SPEC', finite_all=True)
    restart = inspect_restart(model)
    if restart['errors'] or restart['mode'] != 'continuation' or restart['pointer']['iterations'] != 1:
        raise RunnerError('Initialization-only recovery lacks its initial checkpoint')
    physics = checkpoint_physics(model)
    source = result['initialization'].get('structure_seed')
    if source:
        if any(snapshot(Path(p['path'])) != p for p in [source['source'], *source['dependencies']]):
            raise RunnerError('LTE structure source changed during initialization; review the seed')
        if any(abs(a/b-1)>1e-12 for a,b in zip(physics['temperature'],source['temperatures'])) or len(physics['temperature'])!=source['depths']:
            raise RunnerError('Native initialization did not preserve the reviewed LTE/hydro temperatures')
    return {'initialized_only': True, 'records': [], 'iterations': 0, 'full_iterations': 0,
            'candidate': False, 'fresh_verified': False, 'checkpoint': 1,
            'hydro_revisions': [], 'ng_accelerations': [],
            'charge_relative_error': physics['charge_relative_error']}


HYDRO_MESSAGE = 'Revised hydrostatic structure and output new RVSIG_COL file'


def revisions(text):
    """Return solver iterations followed by a completed native hydro revision."""
    result, current = [], None
    for line in text.splitlines():
        match = re.search(r'Current great iteration count is\s+(\d+)', line)
        if match:
            current = int(match[1])
        if HYDRO_MESSAGE in line:
            if current is None or current in result:
                raise RunnerError('Ambiguous native hydro completion evidence')
            result.append(current)
    return result
