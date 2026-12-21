"""Bounded, read-only convergence plot history; never input to convergence acceptance."""
import calendar
import json
from html import escape
import math
from pathlib import Path
import re
import time

from .bulk_convergence import recorded_steps
from .convergence import (bulk_plots, convergence_plots, parse_iteration_records, parse_run_started_epoch,
                          run_segments)
from .history import safe_path, HistoryError

MAX_RUNS = 250
MAX_BYTES = 64 * 1024 * 1024
MAX_FILE_BYTES = 8 * 1024 * 1024
MAX_RECORDS = 5000
METRICS = ('solver_maximum_change', 'maximum_increase_percent',
           'maximum_decrease_percent', 'spectrum_latest_change_percent')
RUN_ID = re.compile(r'^\d{8}T\d{6}Z-(?:auto-)?[a-f0-9]{8}$')


def _finite_number(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _records(values):
    result = []
    if not isinstance(values, list):
        return result
    for value in values[:MAX_RECORDS]:
        if not isinstance(value, dict):
            continue
        iteration = value.get('global_iteration')
        solver = value.get('solver_maximum_change')
        if (type(iteration) is not int or not 0 <= iteration < 2**53 or
                not _finite_number(solver) or solver < 0):
            continue  # Do not display an incomplete solve as an archived correction.
        row = {'global_iteration':iteration, 'run_iteration':len(result)+1}
        for key in METRICS:
            number = value.get(key)
            if _finite_number(number) and number >= 0:
                row[key] = number
        luminosity = value.get('luminosity_difference_percent')
        if _finite_number(luminosity):
            row['luminosity_difference_percent'] = luminosity
        row['lambda_iteration'] = value.get('lambda_iteration') is True
        row['temperature_fixed'] = value.get('temperature_fixed') is True
        row['ba_computed'] = value.get('ba_computed') if type(value.get('ba_computed')) is bool else None
        result.append(row)
    return result


def _fingerprint(records):
    return json.dumps(records, sort_keys=True, allow_nan=False)


FRESH_START = 'Starting a new model'


def _run_epoch(name):
    try:
        return calendar.timegm(time.strptime(name[:16], '%Y%m%dT%H%M%SZ'))
    except ValueError:
        return None


def _lineage(entries, boundary):
    """Entries whose iterations lead to the current checkpoint, newest first.

    ``boundary`` is the last iteration the current run inherited (None when
    unknown, 0 after a fresh start). Walking back in time, an entry
    contributes only its iterations up to the boundary, which then moves to
    that entry's own start. An entry with none of them was abandoned (a
    rewind or another branch); rolled-back attempts never count, and a fresh
    start ends the chain.
    """
    chain = []
    if boundary == 0:
        return chain
    for entry in sorted(entries, key=lambda e:e['time'], reverse=True):
        if entry['status'] == 'rolled back':
            continue
        if entry['records']:
            rows = [r for r in entry['records'] if boundary is None or r['global_iteration'] <= boundary]
            if not rows:
                continue
            chain.append((entry, rows))
            boundary = rows[0]['global_iteration']-1
            if entry['start'] is not None:
                boundary = min(boundary, entry['start'])
        elif entry['start'] is not None and not entry['fresh'] and (boundary is None or entry['start'] < boundary):
            # A run without readable records (cancelled, say) still continued the chain from here.
            boundary = entry['start']
        if entry['fresh']:
            break
    return chain


def correction_history(model):
    """Earlier runs on the current checkpoint chain, back to the latest fresh start."""
    budget = MAX_BYTES
    limited = False

    def read(path, *, tail=False):
        nonlocal budget, limited
        try:
            if path.is_symlink() or not path.is_file():
                return ''
            size = path.stat().st_size
            count = min(size, MAX_FILE_BYTES, budget)
            if count < size:
                limited = True
                if not tail:
                    return ''
            if count <= 0:
                return ''
            with path.open('rb') as stream:
                if count < size:
                    stream.seek(size-count)
                    stream.readline()
                data = stream.read(count)
            budget -= len(data)
            return data.decode('utf-8', errors='replace')
        except OSError:
            return ''

    def archived(relative):
        try:
            return safe_path(model, relative)
        except HistoryError:
            return None

    def document(path):
        try:
            value = json.loads(read(path)) if path else {}
            return value if isinstance(value, dict) else {}
        except (ValueError, RecursionError):
            return {}

    current = run_segments(read(model/'OUTGEN', tail=True))
    current_stamp = current[-1][0] if current else None
    current_rows = _records(parse_iteration_records(current[-1][1])) if current else []
    current_fingerprint = _fingerprint(current_rows)
    # The last iteration the current run inherited; None leaves it open.
    if current and FRESH_START in current[-1][1]:
        boundary = 0
    elif current_rows:
        boundary = current_rows[0]['global_iteration']-1
    else:
        boundary = None
    entries = {}

    def add(stamp, rows, label, status, *, phase='', when=None, fresh=False, start=None, structural=None):
        nonlocal limited
        if isinstance(rows, list) and len(rows) > MAX_RECORDS:
            limited = True
        rows = _records(rows)
        if (stamp == current_stamp or stamp is None) and rows and _fingerprint(rows) == current_fingerprint:
            return
        epoch = parse_run_started_epoch(stamp)
        key = (stamp, _fingerprint(rows)) if rows else ('run', label)
        entries[key] = dict(records=rows, label=str(label)[:160],
                            status=status[:120] if isinstance(status, str) else 'unknown',
                            phase=phase[:120] if isinstance(phase, str) else '',
                            time=epoch if epoch is not None else when if when is not None else 0,
                            fresh=fresh, start=start, structural=structural or [])

    for index, (stamp, text) in enumerate(current[:-1]):
        add(stamp, parse_iteration_records(text), stamp or f'Earlier OUTGEN segment {index+1}', 'earlier OUTGEN',
            fresh=FRESH_START in text)
    root = archived(Path('.cmfgen-runs'))
    folders = []
    if root and root.is_dir():
        folders = sorted((p for p in root.iterdir() if RUN_ID.fullmatch(p.name) and
                          not p.is_symlink() and p.is_dir()), key=lambda p:p.name)
        if len(folders) > MAX_RUNS:
            limited = True
        folders = folders[-MAX_RUNS:]
    overrides = {}
    for folder in reversed(folders):
        if '-auto-' not in folder.name:
            continue
        report = document(archived(Path('.cmfgen-runs')/folder.name/'result.json'))
        attempts = report.get('attempts', [])
        if not isinstance(attempts, list):
            continue
        attempts = attempts[:MAX_RUNS]
        rollback_start = None
        rollback = report.get('provisional_recovery_rolled_back')
        for index, attempt in enumerate(attempts):
            decision = attempt.get('decision') if isinstance(attempt, dict) else None
            if (rollback and isinstance(decision, dict) and decision.get('policy_id') == rollback and
                    decision.get('kind') == 'action' and decision.get('steps')):
                rollback_start = index
        for index, attempt in enumerate(attempts):
            if not isinstance(attempt, dict):
                continue
            # Foreign-machine absolute paths are labels only, never opened.
            name = str(attempt.get('journal', '')).replace('\\','/').rstrip('/').rsplit('/',1)[-1]
            evidence = attempt.get('evidence') or {}
            if RUN_ID.fullmatch(name) and isinstance(evidence, dict):
                overrides[name] = (evidence.get('records', []),
                    'rolled back' if attempt.get('checkpoint_restored') or
                        (rollback_start is not None and index >= rollback_start) else attempt.get('status', 'unknown'),
                    attempt.get('phase', ''))
    # Newest runs get priority when the byte limit is reached.
    names = sorted({p.name for p in folders if '-auto-' not in p.name} | set(overrides), reverse=True)
    if len(names) > MAX_RUNS:
        limited = True
    for name in names[:MAX_RUNS]:
        relative = Path('.cmfgen-runs')/name
        log = archived(relative/'main/OUTGEN')
        segments = run_segments(read(log, tail=True)) if log else []
        override = overrides.get(name)
        metadata = document(archived(relative/'result.json'))
        plan = document(archived(relative/'plan.json'))
        if plan and plan.get('stage') != 'main':
            continue
        restart = plan.get('restart') if isinstance(plan.get('restart'), dict) else {}
        pointer = restart.get('pointer') if isinstance(restart.get('pointer'), dict) else {}
        planned_fresh = restart.get('mode') == 'fresh'
        planned_start = (pointer.get('iterations') if restart.get('mode') == 'continuation' and
                         type(pointer.get('iterations')) is int else 0 if planned_fresh else None)
        status = override[1] if override else metadata.get('status', 'unknown')
        structural = recorded_steps(metadata.get('structural_steps'), MAX_RECORDS)
        when = _run_epoch(name)
        for index, (stamp, text) in enumerate(segments):
            last = index == len(segments)-1
            rows = override[0] if override and _records(override[0]) and last else parse_iteration_records(text)
            add(stamp, rows, name, status if last else 'earlier appended segment',
                phase=override[2] if override and last else '', when=when,
                fresh=FRESH_START in text or (index == 0 and planned_fresh),
                start=planned_start if index == 0 else None, structural=structural if last else None)
        if not segments:
            add(None, override[0] if override else [], name, status, phase=override[2] if override else '',
                when=when, fresh=planned_fresh, start=planned_start, structural=structural)
    data = []
    luminosity_data = []
    structural_data = []
    record_count = 0
    run_count = 0

    def earlier(trace, label, status, phase, details, value):
        name = trace['name']
        # One legend entry per quantity: the page groups the current trace under its name, so
        # clicking it toggles the earlier runs too (model_convergence.js).
        trace.update(name='Earlier: '+name, legendgroup=name, showlegend=False, opacity=.5)
        if 'line' in trace:
            trace['line'] = {**trace['line'], 'dash':'dot', 'width':1.5}
        trace['customdata'] = [[escape(label), escape(status), escape(phase), *details(x, i)]
                               for i, x in enumerate(trace['x'])]
        trace['hovertemplate'] = ('Run %{customdata[0]}<br>%{customdata[1]} %{customdata[2]}<br>'
                                  'Iteration %{x}: %{customdata[3]}, %{customdata[4]}<br>'+value+'<extra></extra>')
        return trace

    for entry, rows in _lineage(entries.values(), boundary):
        if record_count+len(rows) > MAX_RECORDS:
            limited = True
            continue
        record_count += len(rows)
        plots = convergence_plots(rows)
        if not plots or not plots[0]['data']:
            continue
        run_count += 1
        by_iteration = {r['global_iteration']:r for r in rows}

        def mode(x, _index, by_iteration=by_iteration):
            return ['Lambda' if by_iteration[x]['lambda_iteration'] else 'full',
                    'fixed T' if by_iteration[x]['temperature_fixed'] else 'variable T']

        for plot in plots:
            destination = luminosity_data if plot['history_key'] == 'luminosity_data' else data
            for trace in plot['data']:
                destination.append(earlier(trace, entry['label'], entry['status'], entry['phase'], mode,
                                           trace['name']+'=%{y:.6g}'))
        steps = [s for s in entry['structural'] if s['global_iteration'] in by_iteration]
        for trace in bulk_plots({'available':True, 'steps':steps}, [], [])[0]['data']:
            points = trace['customdata']  # [depth, mode] per point
            structural_data.append(earlier(trace, entry['label'], entry['status'], entry['phase'],
                                           lambda x, i, points=points: [points[i][1], f'depth {points[i][0]}'],
                                           trace['name']+'=%{y:.4g}%'))
    return dict(data=data, luminosity_data=luminosity_data, structural_data=structural_data,
                run_count=run_count, record_count=record_count, limited=limited,
                note='Only runs leading to the current checkpoint are shown, back to the latest fresh start; '
                     'abandoned or rolled-back attempts are left out. History does not change convergence assessment.')
