"""Detection of stalled corrections, shared by the registry and convergence remedies."""
from __future__ import annotations

from dataclasses import replace
import math

from .decisions import Decision
from .diagnostics import (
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
