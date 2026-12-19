"""Detection of stalled corrections, shared by the registry and convergence remedies."""
from __future__ import annotations

from dataclasses import replace
import math
import statistics

from .decisions import Decision
from .diagnostics import (
    control_value,
    is_full_solve,
    number,
    recent_accepted_batches,
    recent_full_solves,
    recent_temperature_steps,
)


def fresh_matrix_decision(reason, next_phase='iterate'):
    return Decision('action', reason, action='fresh_jacobian', next_phase=next_phase,
                    changes={'VADAT': {'COMP_BA': 'T', 'N_FIX_BA': '0', 'FIX_BA': '0.0'}},
                    caches=('BAMAT', 'BAMATPNT'))


_STALL_SOLVES = 9


def stall_window(ctx):
    batches = recent_accepted_batches(ctx.evidence, ctx.history, limit=_STALL_SOLVES)
    return batches, recent_full_solves(batches, limit=_STALL_SOLVES)


def correction_progress(ctx, *, full_only=True, repeating_fallback=False):
    rolling = full_only and not repeating_fallback
    if rolling:
        batches, records = stall_window(ctx)
        if len(records) != _STALL_SOLVES:
            return None
        iterations = [r['global_iteration'] for r in records]
        checkpoints = [h for h in batches if h['checkpoint'] >= iterations[0]][-3:]
        vectors = recent_temperature_steps(ctx.model, batches, limit=_STALL_SOLVES)
        thermal = [max(abs(v) for v in vector) for _, vector in vectors]
        if [iteration for iteration, _ in vectors] != iterations:
            thermal = []
    else:
        checkpoints = recent_accepted_batches(ctx.evidence, ctx.history, limit=3)
        if len(checkpoints) < 3:
            return None
        if repeating_fallback:
            # Provisional verification can compare like phases of a repeated
            # native fallback schedule before a contiguous full window exists.
            schedules = [tuple((bool(r.get('lambda_iteration')), bool(r.get('temperature_fixed')))
                               for r in h['records']) for h in checkpoints]
            full = (False, False)
            if len(set(schedules)) != 1 or full not in schedules[0] or all(mode == full for mode in schedules[0]):
                return None
            records = [next(r for r in reversed(h['records']) if is_full_solve(r)) for h in checkpoints]
        else:
            records = [h['records'][-1] for h in checkpoints]
        tails = [h['raw_temperature_steps'][-1] for h in checkpoints if h.get('raw_temperature_steps')]
        thermal = []
        if len(tails) == len(records) and all(
                len(row) == ctx.evidence['counts']['nd'] and
                all(isinstance(v, (int, float)) and math.isfinite(v) for v in row) for row in tails):
            thermal = [max(abs(v) for v in row) for row in tails]

    def valid(values):
        return all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0 for v in values)

    recent = [r.get('solver_maximum_change') for r in records]
    if not valid(recent):
        return None
    saturated = any(v >= 1.0e7 for v in recent)
    trends = {'solver_maximum_change': recent}
    if saturated:
        # SOLVEBA caps a requested decrease >=99.999% at 1e7. Equal caps
        # cannot demonstrate a plateau; use the uncapped printed extrema.
        trends = {key: [r.get(key) for r in records]
                  for key in ('maximum_increase_percent', 'maximum_decrease_percent')}
        if not all(valid(values) for values in trends.values()):
            return None
    if thermal and valid(thermal):
        trends['raw_temperature_maximum_percent'] = thermal
    # Counts describe the final solve, which may be a lambda step. Only
    # compare them when those final solves have the same iteration mode.
    modes = {(h['records'][-1].get('lambda_iteration', False),
              h['records'][-1].get('temperature_fixed', False)) for h in checkpoints}
    if len(checkpoints) >= 2 and len(modes) == 1:
        totals = [h['counts']['totals'] for h in checkpoints]
        for label in sorted(set.intersection(*(set(t) for t in totals))):
            values = [t[label] for t in totals]
            if float(label.removesuffix('%')) >= ctx.evidence['epsilon_percent'] and valid(values):
                trends['count_above_' + label] = values
    if not saturated:
        for key in ('maximum_increase_percent', 'maximum_decrease_percent'):
            values = [r.get(key) for r in records]
            if valid(values):
                trends[key] = values
    def improving(values):
        return (len(values) >= 3 and all(b < a for a, b in zip(values, values[1:]))) or min(values[1:]) < .98 * values[0]

    # Compare both envelopes in equal groups of consecutive solves. A phase
    # sampled at a batch endpoint can hide progress elsewhere in that batch.
    groups = {key: [values[i:i+3] for i in range(0, _STALL_SOLVES, 3)]
              for key, values in trends.items() if rolling and not key.startswith('count_above_')}
    lows = {**trends, **{key: [min(group) for group in blocks] for key, blocks in groups.items()}}
    highs = {key: [max(group) for group in blocks] for key, blocks in groups.items()}
    evidence = {'saturated_solver_metric': saturated,
                'solver_maximum_changes': recent, 'correction_trends': trends,
                'improving_diagnostics': [key for key, values in lows.items()
                                          if improving(values) or (key in highs and improving(highs[key]))]}
    if rolling:
        evidence.update(stall_iterations=iterations, correction_comparisons=lows,
                        upper_correction_comparisons=highs,
                        count_checkpoints=[h['checkpoint'] for h in checkpoints])
    return evidence


def stall_decision(ctx, *, repeating_fallback=False):
    evidence = correction_progress(ctx, repeating_fallback=repeating_fallback)
    if evidence is None:
        return None
    if evidence['improving_diagnostics']:
        return Decision('continue', 'Correction diagnostics show continuing progress', evidence=evidence)
    if number(ctx.model, 'VADAT', 'N_FIX_BA', 0) != 0 or number(ctx.model, 'VADAT', 'FIX_BA', 0) != 0:
        return replace(fresh_matrix_decision('Corrections stalled; check the matrix before considering further changes'),
                       evidence=evidence)
    return Decision('stop', 'Corrections stalled despite fresh matrices; no supported automatic adjustment',
                    evidence=evidence)


def _largest_change(record):
    """Largest printed population change of one iteration, or None."""
    values = [record.get(key) for key in ('maximum_increase_percent', 'maximum_decrease_percent')]
    if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in values):
        return None
    return max(abs(v) for v in values)


_STALE_RESTART_BATCHES = 3
_STALE_RESTART_RATIO = 2.0


def stale_restart_matrix(ctx):
    """Recompute BA at batch restarts when the reused matrix makes the worst step.

    With COMP_BA=F every native launch reuses the saved BAMAT for its first
    iteration ("BA matrix **NOT** computed"), whatever the current changes.
    Within a run CMFGEN reuses BA only once changes are below FIX_BA. Batched
    automatic runs restart every few iterations, so far from convergence each
    restart linearizes with a matrix from before the latest Lambda or full
    step. When that first step is repeatedly the batch's largest change, and
    well above the freshly computed full steps of the same batch, restarts
    should recompute BA as an uninterrupted native run would.

    Fresh linearizations are compared whether or not CMFGEN held T fixed:
    after a large step SOLVE_FOR_POPS fixes T over the offending depths for
    the rest of the run, so the restart may be the batch's only T-varying step.
    """
    if control_value(ctx.model, 'VADAT', 'COMP_BA', 'F').upper().strip('.') not in {'F', 'FALSE'}:
        return None
    threshold = number(ctx.model, 'VADAT', 'FIX_BA', 15.0)
    batches = recent_accepted_batches(ctx.evidence, ctx.history, limit=_STALE_RESTART_BATCHES)
    if len(batches) != _STALE_RESTART_BATCHES:
        return None
    observations = []
    for batch in batches:
        records = batch['records']
        first = records[0]
        if first.get('ba_computed') is not False or first.get('lambda_iteration'):
            return None
        fresh = [_largest_change(r) for r in records[1:]
                 if r.get('ba_computed') is True and not r.get('lambda_iteration')]
        changes = [_largest_change(r) for r in records]
        restart = changes[0]
        if restart is None or not fresh or None in fresh or None in changes:
            return None
        if (restart < max(changes) or max(fresh) < threshold or
                restart < _STALE_RESTART_RATIO * max(fresh)):
            return None
        observations.append({'restart_iteration': first['global_iteration'],
                             'restart_change_percent': restart,
                             'largest_fresh_full_change_percent': max(fresh)})
    return Decision('action', 'Each batch restart reuses a stale BA matrix (COMP_BA=F) and makes the '
                    'largest correction far from convergence; recompute BA at restarts',
                    action='restart_matrix', changes={'VADAT': {'COMP_BA': 'T'}},
                    evidence={'stale_restarts': observations, 'fix_ba_percent': threshold})


_PROGRESS_BATCHES = 8
_PROGRESS_FACTOR = 0.5
_PROGRESS_FLOOR_PERCENT = 100.0


def no_progress(ctx):
    """Stop for review when large corrections show no trend over many batches.

    The stall checks need unbroken runs of full solves, so they never apply
    while CMFGEN alternates full and Lambda iterations (LAM_VAL/NUM_LAM).
    Each batch is summarised by the median of its iterations' largest
    changes, which mixes those phases evenly and ignores single spikes.
    Over the batches since the last intervention, progress means the best
    median of the later half is at most half the best of the earlier half.
    Small corrections are left to the stall and convergence policies.
    """
    batches = recent_accepted_batches(ctx.evidence, ctx.history, limit=_PROGRESS_BATCHES)
    if len(batches) != _PROGRESS_BATCHES:
        return None
    medians = []
    for batch in batches:
        changes = [_largest_change(r) for r in batch['records']]
        if not changes or None in changes:
            return None
        medians.append(statistics.median(changes))
    half = _PROGRESS_BATCHES // 2
    earlier, later = min(medians[:half]), min(medians[half:])
    if later < _PROGRESS_FLOOR_PERCENT or later <= _PROGRESS_FACTOR * earlier:
        return None
    iterations = sum(len(batch['records']) for batch in batches)
    return Decision('stop', f'No progress in {iterations} iterations: the median largest correction per batch '
                    f'stayed above {_PROGRESS_FLOOR_PERCENT:g}% (best {earlier:.4g}% before, {later:.4g}% after); '
                    'review the iteration controls and the model',
                    evidence={'batch_median_changes_percent': medians,
                              'checkpoints': [batch['checkpoint'] for batch in batches]})
