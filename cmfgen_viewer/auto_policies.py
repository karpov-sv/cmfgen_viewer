"""Versioned diagnosis -> remedy registry for the unattended main-stage loop.

Rules inspect evidence and return declarative decisions. They never mutate
the workspace or launch processes. The controller owns locking, budgets,
rollback, execution and journals, including provisional multi-step remedies.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import math
import re
from typing import Callable

from .auto_diagnostics import (control_value, is_full_solve, number, recent_accepted_batches, recent_full_solves,
                               recent_temperature_steps, recovery_action, temperature_cycle)
from .auto_hydro import bridge_evidence, enabled, guard_measurements, revisions
from .model.control_files import control_occurrences
from .model.initialization import lte_initialization_controls
from .model.pop_initialization import POP_MARKER, pop_source_evidence
from .core.errors import RunnerError

DEFAULT_MAX_ATTEMPTS = 100
DEFAULT_MAX_ITERATIONS = 500


@dataclass(frozen=True)
class RecoveryStep:
    name: str
    iterations: int
    validate: Callable
    native_options: dict = field(default_factory=dict)
    repeat_on_native_fallback: bool = False
    initialization_only: bool = False


@dataclass(frozen=True)
class Decision:
    kind: str  # continue, action, stop, converged
    reason: str
    policy_id: str = ''
    action: str = ''
    changes: dict = field(default_factory=dict)
    caches: tuple = ()
    steps: tuple = ()
    next_phase: str = 'iterate'
    evidence: dict = field(default_factory=dict)
    batch_iterations: int | None = None
    retain_failed_checkpoint: bool = False
    preserve_caches: bool = False
    reversible_trial: bool = False

    def summary(self):
        return {'policy_id': self.policy_id, 'kind': self.kind, 'reason': self.reason,
                'action': self.action, 'changes': self.changes, 'caches': list(self.caches),
                'next_phase': self.next_phase, 'evidence': self.evidence,
                'batch_iterations': self.batch_iterations,
                'retain_failed_checkpoint': self.retain_failed_checkpoint,
                'preserve_caches': self.preserve_caches,
                'reversible_trial': self.reversible_trial,
                'steps': [{'name': s.name, 'iterations': s.iterations,
                           'native_options': s.native_options,
                           **({'repeat_on_native_fallback': True} if s.repeat_on_native_fallback else {}),
                           **({'initialization_only': True} if s.initialization_only else {})}
                          for s in self.steps]}


@dataclass(frozen=True)
class Context:
    model: object
    when: str
    native_plan: dict
    native_result: dict
    before: dict
    evidence: dict
    history: list
    phase: str
    actions: list
    log: str
    original_controls: dict = field(default_factory=dict)
    remaining_iterations: int = 0
    remaining_attempts: int = 0
    prior_actions: list = field(default_factory=list)
    diagnostic_only: bool = False


@dataclass(frozen=True)
class Policy:
    id: str
    version: int
    when: str
    description: str
    evaluate: Callable
    max_applications: int | None = None


class Declined(Exception):
    """Recognized problem, but this remedy's prerequisites are not established."""


class TrialRejected(RunnerError):
    """Valid trial evidence disproves a performance adjustment; restore and continue."""


class VerificationPending(Exception):
    """A physically audited native fallback needs another verification batch."""
    def __init__(self, reason, checks):
        super().__init__(reason)
        self.checks = checks


def _invalid_state(ctx):
    findings = [finding for step in ctx.native_result.get('passes', [])
                for finding in step.get('diagnostic_findings', [])
                if finding.get('code') in {'nonfinite_model_state', 'invalid_checkpoint'}]
    if findings:
        return Decision('stop', '; '.join(f['title'] + ': ' + f['message'] for f in findings),
                        evidence={'diagnostic_findings': findings})


def _missing_chk_ng(ctx):
    passes = ctx.native_result.get('passes', [])
    findings = [f for p in passes for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error']
    if not any(f['code'] == 'missing_chk_ng' for f in findings):
        return None
    if (len(passes) != 1 or passes[0].get('returncode') != 0 or
            {f['code'] for f in findings} != {'missing_chk_ng'} or
            any('Current great iteration count' in text for text in
                (ctx.log, passes[0].get('diagnostic_tail', '')))):
        raise Declined('Adding [CHK_NG] requires an isolated native startup stop before iteration')
    controls = control_occurrences((ctx.model/'VADAT').read_text())
    if controls.get('CHK_NG') or controls.get('NG_CHK'):
        raise Declined('VADAT already contains [CHK_NG] or [NG_CHK]; review the existing setting')
    return Decision('action', 'CMFGEN requires [CHK_NG]. Add the documented compatibility value F and retry',
                    action='missing_chk_ng', changes={'VADAT': {'CHK_NG': 'F'}},
                    evidence={'diagnostic_findings': findings})


def _pop_bootstrap_check(ctx):
    text = '\n'.join([ctx.log, *(p.get('diagnostic_tail', '') for p in ctx.native_result.get('passes', []))])
    if ((ctx.native_plan.get('initialization') or {}).get('method') != 'POP' or
            (ctx.native_result.get('initialization') or {}).get('method') != 'POP' or
            POP_MARKER not in text):
        raise RunnerError('POP recovery did not confirm native population interpolation and charge conservation')
    return {'pop_bootstrap_completed': True}


def _pop_continuation_check(ctx):
    if (ctx.native_plan.get('initialization') or
            ctx.native_plan['restart']['mode'] != 'continuation' or
            ctx.native_result.get('startup_observed', {}).get('mode') != 'continuation'):
        raise RunnerError('POP recovery did not verify continuation with normal initialization controls')
    return {'pop_recovery_verified': True}


def _pop(ctx):
    findings = [f for p in ctx.native_result.get('passes', [])
                for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error']
    if (not any(f['code'] == 'initial_population_scaling' for f in findings) or
            control_value(ctx.model, 'VADAT', 'LIN_INT', '').upper().strip('.') not in {'T', 'TRUE'}):
        return None
    if {f['code'] for f in findings} != {'initial_population_scaling'}:
        raise Declined('Population initialization failure is accompanied by another diagnosed error')
    if ctx.native_plan['restart']['mode'] != 'fresh':
        raise Declined('POP recovery applies only to fresh startup; preserving the continuation checkpoint')
    texts = [ctx.log, *(p.get('diagnostic_tail', '') for p in ctx.native_result.get('passes', []))]
    if any(re.search(r'Current great iteration count is\s+\d+', text, re.I) for text in texts):
        raise Declined('Iteration already began; POP reseeding is not a continuation remedy')
    method = control_value(ctx.model, 'VADAT', 'DC_METH', '').upper()
    if ctx.native_plan.get('initialization') or ctx.native_result.get('initialization') or method == 'POP':
        raise Declined('Explicit initialization was already in use; another POP retry is unsupported')
    if method not in {'R', 'TR', 'ED', 'SPH_TAU'}:
        raise Declined('POP recovery requires an explicit legacy departure-coefficient interpolation method')
    try:
        evidence = pop_source_evidence(ctx.model, ctx.native_plan)
    except (OSError, ValueError) as exc:
        raise Declined(str(exc)) from exc
    return Decision('action', 'Confirmed fresh-start population failure with interpolation enabled; '
                    'try temporary DC_METH=POP and verify normal continuation',
                    action='pop_initialization', evidence=evidence,
                    steps=(RecoveryStep('pop_initialization', 2, _pop_bootstrap_check,
                                        {'pop_initialization': True}),
                           RecoveryStep('pop_continuation', 2, _pop_continuation_check)))


def _lte_bootstrap_check(ctx):
    if ((ctx.native_plan.get('initialization') or {}).get('method') != 'LTE' or
            (ctx.native_result.get('initialization') or {}).get('method') != 'LTE'):
        raise RunnerError('LTE recovery did not install the temporary initialization controls')
    return {'lte_bootstrap_completed': True,
            'lte_t_exc': ctx.native_plan['initialization']['t_exc']}


def _lte_continuation_check(ctx):
    if (ctx.native_plan.get('initialization') or
            ctx.native_plan['restart']['mode'] != 'continuation' or
            ctx.native_result.get('startup_observed', {}).get('mode') != 'continuation'):
        raise RunnerError('LTE recovery did not verify continuation with normal initialization controls')
    return {'lte_recovery_verified': True}


def _lte(ctx):
    # Interpolating source models belong to the POP rule; do not recommend
    # disabling interpolation as an alternative LTE recovery.
    if control_value(ctx.model, 'VADAT', 'LIN_INT', '').upper().strip('.') in {'T', 'TRUE'}:
        return None
    findings = [f for p in ctx.native_result.get('passes', [])
                for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error']
    if not any(f['code'] == 'initial_population_scaling' for f in findings):
        return None
    if {f['code'] for f in findings} != {'initial_population_scaling'}:
        raise Declined('Population initialization failure is accompanied by another diagnosed error')
    if ctx.native_plan['restart']['mode'] != 'fresh':
        raise Declined('LTE recovery applies only to fresh startup; preserving the continuation checkpoint')
    texts = [ctx.log, *(p.get('diagnostic_tail', '') for p in ctx.native_result.get('passes', []))]
    if any(re.search(r'Current great iteration count is\s+\d+', text, re.I) for text in texts):
        raise Declined('Iteration already began; LTE reseeding is not a continuation remedy')
    if (ctx.native_plan.get('initialization') or ctx.native_result.get('initialization') or
            control_value(ctx.model, 'VADAT', 'DC_METH', '').upper() == 'LTE'):
        raise Declined('LTE initialization was already in use; another LTE retry is unsupported')
    if control_value(ctx.model, 'VADAT', 'LIN_INT', '').upper().strip('.') not in {'F', 'FALSE'}:
        raise Declined('Automatic LTE recovery requires explicit LIN_INT=F; interpolation controls are preserved')
    t_exc = number(ctx.model, 'VADAT', 'T_EXC', 1.0)
    try:
        lte_initialization_controls((ctx.model/'VADAT').read_text(), t_exc)
    except (OSError, ValueError) as exc:
        raise Declined(str(exc)) from exc
    return Decision('action', 'Confirmed fresh-start population failure before iteration; '
                    'retry with temporary LTE estimates and verify normal continuation',
                    action='lte_initialization', evidence={'t_exc': t_exc, 't_exc_units': '10000 K',
                        'diagnoses': list(dict.fromkeys(f['evidence'] for f in findings))},
                    steps=(RecoveryStep('lte_initialization', 2, _lte_bootstrap_check,
                                        {'lte_initialization': True, 't_exc': t_exc}),
                           RecoveryStep('lte_continuation', 2, _lte_continuation_check)))


def _hydro_bridge_check(ctx):
    if len(revisions(ctx.log)) != 1:
        raise RunnerError('Hydro bridge did not complete exactly one scheduled revision')
    return {'hydro_bridge_completed': True}


def _hydro_guarded_check(ctx):
    measured = guard_measurements(ctx.model, ctx.before)
    if not enabled(ctx.model, 'STOP_IF_MW', 'T') or not (
            0.5 <= measured['luminosity_min'] <= measured['luminosity_max'] <= 2):
        raise RunnerError('Guarded follow-up failed the luminosity checks')
    return {'guarded_measurements': measured, 'hydro_recovery_verified': True}


def _hydro_seed_check(ctx):
    from .runner.checkpoint_physics import checkpoint_physics
    from .model.pop_initialization import POP_MARKER
    from .model.checkpoint_state import inspect_restart
    records = ctx.evidence['records']
    restart = inspect_restart(ctx.model)
    if (not enabled(ctx.model, 'STOP_IF_MW', 'T') or
            ctx.native_result['passes'][-1].get('startup_observed', {}).get('mode') != 'fresh' or
            POP_MARKER not in ctx.log or len(records) != 1 or
            records[0]['global_iteration'] != 1 or records[0].get('lambda_iteration') or
            records[0].get('temperature_fixed') or ctx.evidence['hydro_revisions'] or
            restart['errors'] or restart['pointer']['iterations'] != 1):
        raise RunnerError('Startup hydro seed did not produce the expected healthy iteration-1 POP checkpoint')
    physical = checkpoint_physics(ctx.model)
    return {'startup_pop_checkpoint_verified': True,
            'seed_charge_relative_error': physical['charge_relative_error']}


def _startup_hydro(ctx):
    from .auto_hydro import startup_hydro_evidence
    codes = {f['code'] for p in ctx.native_result.get('passes', [])
             for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error'}
    if ('inner_flux_accuracy' not in codes or not enabled(ctx.model, 'DO_HYDRO') or
            number(ctx.model, 'HYDRO_DEFAULTS', 'N_ITS') != 0 or
            number(ctx.model, 'HYDRO_DEFAULTS', 'ITS_DONE') != 0):
        return None
    try:
        evidence = startup_hydro_evidence(ctx.model, ctx.native_plan, ctx.native_result, ctx.before)
    except (OSError, ValueError) as exc:
        raise Declined(str(exc)) from exc
    steps = ((RecoveryStep('hydro_pop_seed', 1, _hydro_seed_check,
                          {'hydro_seed_probe': True, 'pop_initialization': True}),)
             if evidence['fresh_seed_required'] else ())
    steps += (RecoveryStep('hydro_bridge', 1, _hydro_bridge_check,
                           {'hydro_recovery_probe': True}),
              RecoveryStep('hydro_guarded', 2, _hydro_guarded_check))
    return Decision('action', 'Positive startup luminosity deficit with DO_HYDRO=T but no scheduled revisions; '
                    'schedule one revision, seed POP if necessary, and verify guarded continuation',
                    action='startup_hydro', evidence=evidence,
                    changes={'HYDRO_DEFAULTS': ({'N_ITS': '1', 'ITS_DONE': '0'}
                                if evidence['fresh_seed_required'] else {'N_ITS': '1'}),
                             'VADAT': {'COMP_BA': 'T', 'N_FIX_BA': '0', 'FIX_BA': '0.0'}},
                    caches=('BAMAT', 'BAMATPNT', 'EDDFACTOR', 'EDDFACTOR_INFO'), steps=steps)


def _hydro(ctx):
    codes = {f['code'] for p in ctx.native_result.get('passes', [])
             for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error'}
    if 'inner_flux_accuracy' not in codes:
        return None
    try:
        evidence = bridge_evidence(ctx.model, ctx.native_plan, ctx.native_result, ctx.before)
    except (OSError, ValueError) as exc:
        raise Declined(str(exc)) from exc
    return Decision('action', 'One scheduled hydro iteration with temporary STOP_IF_MW=F; '
                    'restore guard on every exit and require a guarded follow-up',
                    action='hydro_bootstrap', evidence=evidence,
                    steps=(RecoveryStep('hydro_bridge', 1, _hydro_bridge_check,
                                        {'hydro_recovery_probe': True}),
                           RecoveryStep('hydro_guarded', 2, _hydro_guarded_check)))


def _cache(ctx):
    if recovery_action(ctx.native_result) == 'radiation_cache':
        return Decision('action', 'Native explicitly reported incorrect reading of EDDFACTOR; '
                        'retry once from the restored checkpoint', action='radiation_cache',
                        caches=('EDDFACTOR', 'EDDFACTOR_INFO'))


def _nonfinite_cache(ctx):
    # An unknown layout or a generic native crash is never evidence of a
    # corrupt cache. Inspect only when reuse was explicitly requested.
    if control_value(ctx.model, 'VADAT', 'COMP_F', '').upper().strip('.') not in {'F', 'FALSE'}:
        return
    from .runner.radiation_cache import inspect_radiation_cache
    evidence = inspect_radiation_cache(ctx.model)
    if evidence['status'] != 'nonfinite':
        return
    if enabled(ctx.model, 'USE_FIXED_J'):
        return Decision('stop', 'Nonfinite EDDFACTOR cannot be regenerated with USE_FIXED_J=T',
                        evidence=evidence)
    return Decision('action', 'Recognized EDDFACTOR contains nonfinite radiation data; '
                    'preserve it and regenerate radiation before native execution',
                    action='nonfinite_radiation_cache', changes={'VADAT': {'COMP_F': 'T'}},
                    caches=('EDDFACTOR', 'EDDFACTOR_INFO'), preserve_caches=True,
                    evidence=evidence)


def _verified(ctx):
    if ctx.phase == 'verify' and ctx.evidence['fresh_verified']:
        return Decision('converged', 'Verified with fresh Jacobians')


def _candidate(ctx):
    if ctx.evidence['candidate']:
        final = ctx.evidence.get('records', [])[-2:]
        if ctx.phase == 'advisory' and len(final) == 2 and all(r.get('ba_computed') for r in final):
            # Saved outputs can establish fresh final solves without proving
            # an independent invocation. Retain that provenance limitation,
            # but do not ask the user to repeat those same fresh solves.
            return None
        return _matrix('Two full steps meet the raw and native correction tolerance; '
                       'independently verify with fresh BA', next_phase='verify')


def _matrix(reason, next_phase='iterate'):
    return Decision('action', reason, action='fresh_jacobian', next_phase=next_phase,
                    changes={'VADAT': {'COMP_BA': 'T', 'N_FIX_BA': '0', 'FIX_BA': '0.0'}},
                    caches=('BAMAT', 'BAMATPNT'))


def relaxation_changes(model, evidence, region):
    if control_value(model, 'VADAT', 'SCALE_OPT', '').upper() != 'MAJOR':
        raise RunnerError('Measured oscillation requires review: automatic relaxation supports SCALE_OPT=MAJOR only')
    adjustment = model/'ADJUST_CORRECTIONS'
    keys = control_occurrences(adjustment.read_text()) if adjustment.exists() else {}
    if set(keys) - {'L_ST', 'L_END', 'RELAX', 'T_LIM'}:
        raise RunnerError('Existing ADJUST_CORRECTIONS contains other scoped controls; review before changing its depth range')
    old = number(model, 'ADJUST_CORRECTIONS', 'RELAX', 1.0)
    start = int(number(model, 'ADJUST_CORRECTIONS', 'L_ST', region[0]))
    end = int(number(model, 'ADJUST_CORRECTIONS', 'L_END', region[1]))
    start, end = min(start, region[0]), max(end, region[1])
    if not 1 <= start <= end <= evidence['counts']['nd']:
        raise RunnerError('Existing correction depth range is outside the model grid')
    if end-start+1 > max(1, evidence['counts']['nd']//3):
        raise RunnerError('Oscillation spans too much of the grid for automatic local relaxation')
    if old <= 0 or old > 1:
        raise RunnerError('Existing RELAX is outside the supported automatic under-relaxation range')
    if old <= 0.125:
        raise RunnerError('Persistent cycle at the minimum automatic RELAX; review physics/grid/linearization')
    value = 0.25 if old > 0.25 else 0.125
    return {'ADJUST_CORRECTIONS': {'L_ST': str(start), 'L_END': str(end),
                                  'RELAX': str(value), 'T_LIM': '0.2'}}


def _oscillation(ctx):
    from .auto_recovery import guard_imported_temperature_remedy
    cycle = temperature_cycle(ctx.model, ctx.evidence, ctx.history, raw_only=ctx.diagnostic_only)
    if not cycle:
        return None
    changes = relaxation_changes(ctx.model, ctx.evidence, cycle['oscillating_depths'])
    decision = Decision('action', 'Persistent localized sign-alternating temperature requests; '
                        'restore the pre-relaxation cap so RELAX can act',
                        action='relaxation', changes=changes, evidence=cycle)
    return guard_imported_temperature_remedy(ctx, decision)


_STALL_SOLVES = 9


def stall_window(ctx):
    batches = recent_accepted_batches(ctx.evidence, ctx.history, limit=_STALL_SOLVES)
    return batches, recent_full_solves(batches, limit=_STALL_SOLVES)


def _progress(ctx, *, full_only=True, repeating_fallback=False):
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
    evidence = _progress(ctx, repeating_fallback=repeating_fallback)
    if evidence is None:
        return None
    if evidence['improving_diagnostics']:
        return Decision('continue', 'Correction diagnostics show continuing progress', evidence=evidence)
    if number(ctx.model, 'VADAT', 'N_FIX_BA', 0) != 0 or number(ctx.model, 'VADAT', 'FIX_BA', 0) != 0:
        return replace(_matrix('Corrections stalled; check the matrix before considering further changes'),
                       evidence=evidence)
    return Decision('stop', 'Corrections stalled despite fresh matrices; no supported automatic adjustment',
                    evidence=evidence)


def _fixed(ctx):
    if len(ctx.history) >= 3 and all(h['full_iterations'] == 0 for h in ctx.history[-3:]):
        progress = _progress(ctx, full_only=False)
        needs_lambda_release = any(r.get('lambda_iteration') for h in ctx.history[-3:]
                                   for r in h.get('records', []))
        automatic = (not needs_lambda_release or
                     control_value(ctx.model, 'IN_ITS', 'DO_LAM_AUTO', 'T').upper().strip('.') in {'T', 'TRUE'})
        thermal_release = (not enabled(ctx.model, 'FIX_T') or
                           control_value(ctx.model, 'IN_ITS', 'DO_T_AUTO', 'F').upper().strip('.') in {'T', 'TRUE'})
        from .auto_native_cycle import allows_full
        if allows_full(ctx.model):
            automatic = thermal_release = True
        if automatic and thermal_release and progress and progress['improving_diagnostics']:
            return Decision('continue', 'Native fixed-temperature/Lambda startup is improving; full-step verification still required',
                            evidence=progress)
        return Decision('stop', 'No variable-temperature full steps in three batches and no demonstrated automatic startup progress')


def pending_verification_check(ctx):
    """Diagnose a provisional sequence without nesting another recovery recipe."""
    for check in (_fixed, _oscillation, stall_decision):
        decision = check(ctx)
        if decision and decision.kind in {'stop', 'action'}:
            return replace(decision, kind='stop', action='', changes={},
                           reason='Provisional verification cannot progress safely: ' + decision.reason)
    repeat = stall_decision(ctx, repeating_fallback=True)
    if repeat and repeat.kind in {'stop', 'action'}:
        return replace(repeat, kind='stop', action='', changes={},
                       reason='Provisional verification repeatedly falls back and has stalled: ' + repeat.reason)
    return None


# Order is explicit. Add a tested Policy here; the controller needs no new
# diagnosis branches. Version changes make saved previews require review again.
from .auto_recovery import (temperature_coupling, population_bootstrap, population_guard,
                            ray_refinement, ng_cadence)
from .auto_performance import ba_reuse_trial, relaxation_release
from .auto_ng import bounded_ng_trial, global_ng_trial
from .opacity_recovery import source_opacity_recovery, opacity_lte_seed
from .auto_convergence_remedies import population_relaxation, stalled_transfer_refinement
from .population_projection import localized_population_projection

POLICIES = (
    Policy('nonfinite_radiation_cache', 1, 'prepare', 'Preserve nonfinite EDDFACTOR and recompute radiation before execution', _nonfinite_cache, 1),
    Policy('invalid_numerical_state', 1, 'failure', 'Reject nonfinite model states and invalid selected checkpoints', _invalid_state),
    Policy('missing_chk_ng', 1, 'failure', 'Add the required Ng validity-check control to legacy VADAT', _missing_chk_ng, 1),
    Policy('source_opacity', 1, 'failure', 'Replace a diagnosed nonpositive source opacity floor with the native scattering limiter', source_opacity_recovery, 1),
    Policy('pop_initialization', 1, 'failure', 'Compatible saved-model population interpolation and verified continuation', _pop, 1),
    Policy('lte_initialization', 2, 'failure', 'Confirmed fresh-start population failure: temporary LTE and verified continuation', _lte, 1),
    Policy('opacity_lte_seed', 4, 'failure', 'Audited LTE seed, population bootstrap and full verification after negative fresh POP/LTE radiation', opacity_lte_seed, 1),
    Policy('startup_hydro', 2, 'failure', 'Rearm an unperformed startup hydro revision after a positive POP luminosity deficit', _startup_hydro, 1),
    Policy('hydro_bootstrap', 1, 'failure', 'Scheduled hydro recovery with guard restoration and follow-up', _hydro, 1),
    Policy('radiation_cache', 1, 'failure', 'Explicit EDDFACTOR mismatch recovery', _cache, 1),
    Policy('population_guard', 5, 'failure', 'Physically audited provisional checkpoint after explicit MAX_CHNG stop', population_guard, 1),
    Policy('ray_refinement', 5, 'failure', 'Negative-luminosity coarse-ray recovery with guarded verification', ray_refinement, 1),
    Policy('verified_convergence', 3, 'success', 'Independent fresh-Jacobian acceptance with a stable source and restoration of starting BA reuse', _verified),
    Policy('verify_candidate', 2, 'success', 'Fresh-Jacobian verification of a numerical candidate', _candidate),
    Policy('superlevel_temperature', 3, 'success', 'Superlevel temperature coupling before oscillation damping', temperature_coupling, 1),
    Policy('localized_population_projection', 7, 'success', 'Conservative repair of a diagnosed isolated ionization spike with full native verification', localized_population_projection, 1),
    Policy('population_bootstrap', 8, 'success', 'Bounded fixed-T Lambda population recovery and full verification', population_bootstrap, 1),
    Policy('ng_cadence', 1, 'success', 'Contiguous batches permitting the first native Ng acceleration', ng_cadence, 1),
    Policy('global_ng', 3, 'success', 'Positive global or coupled secant extrapolation for a deep thermal stall, with six ordinary full solves and provisional rollback', global_ng_trial, 3),
    Policy('bounded_ng', 2, 'success', 'One bounded rejected-Ng fallback with six full solves and provisional rollback', bounded_ng_trial, 1),
    Policy('population_relaxation', 5, 'success', 'Guarded half-relaxation for measured small population cycles', population_relaxation, 1),
    Policy('local_relaxation', 3, 'success', 'Measured localized temperature oscillation damping', _oscillation, 2),
    Policy('relaxation_release', 2, 'success', 'Gradually release automatic damping through guarded trials', relaxation_release, 3),
    Policy('ba_reuse_trial', 4, 'success', 'Guarded one-iteration BA reuse after healthy progress or a deep thermal slow tail', ba_reuse_trial, 1),
    Policy('stalled_transfer_refinement', 5, 'success', 'Guarded formal and moment refinement for a small fresh-matrix stall', stalled_transfer_refinement, 1),
    Policy('stalled_corrections', 4, 'success', 'Fresh-matrix test for a stalled correction sequence', stall_decision, 1),
    Policy('fixed_temperature', 4, 'success', 'Detect absence of temperature-varying full steps', _fixed),
)


def manifest():
    if len({p.id for p in POLICIES}) != len(POLICIES):
        raise RunnerError('Duplicate automatic policy identifiers')
    if any(p.when not in {'prepare', 'failure', 'success'} or p.version < 1 or
           (p.max_applications is not None and p.max_applications < 1) for p in POLICIES):
        raise RunnerError('Invalid automatic policy declaration')
    return [{'id': p.id, 'version': p.version, 'when': p.when, 'description': p.description,
             'max_applications': p.max_applications} for p in POLICIES]


def choose(ctx):
    """Return one decision and the ordered diagnosis/refusal trail."""
    trail = []
    for policy in POLICIES:
        if policy.when != ctx.when:
            continue
        try:
            decision = policy.evaluate(ctx)
        except Declined as exc:
            trail.append({'policy_id': policy.id, 'outcome': 'ineligible', 'reason': str(exc)})
            continue
        except (OSError, ValueError) as exc:
            decision = Decision('stop', str(exc))
        if decision is None:
            trail.append({'policy_id': policy.id, 'outcome': 'not_matched'})
            continue
        if (decision.kind not in {'continue', 'action', 'stop', 'converged'} or
                (ctx.when == 'prepare' and (decision.kind == 'converged' or decision.steps or
                                            decision.batch_iterations is not None or decision.retain_failed_checkpoint)) or
                decision.next_phase not in {'iterate', 'verify'} or
                (decision.steps and decision.kind != 'action') or
                (decision.reversible_trial and (
                    policy.id not in {'ba_reuse_trial', 'relaxation_release', 'bounded_ng', 'global_ng'} or
                    len(decision.steps) != (3 if policy.id in {'bounded_ng', 'global_ng'} else 1) or
                    decision.kind != 'action')) or
                (decision.retain_failed_checkpoint and (not decision.steps or policy.id != 'population_guard')) or
                (decision.batch_iterations is not None and
                 (decision.kind != 'action' or type(decision.batch_iterations) is not int or
                  not 2 <= decision.batch_iterations <= 20)) or
                any(type(s.iterations) is not int or
                    (s.iterations != 0 if s.initialization_only else s.iterations < 1) or
                    type(s.initialization_only) is not bool or not callable(s.validate) or
                    (s.initialization_only and (s.repeat_on_native_fallback or decision.reversible_trial)) or
                    type(s.repeat_on_native_fallback) is not bool or
                    (s.repeat_on_native_fallback and (decision.reversible_trial or s.iterations < 2))
                    for s in decision.steps)):
            raise RunnerError(f'Invalid automatic decision from {policy.id}')
        used = sum(a.get('policy_id') == policy.id for a in ctx.actions)
        if decision.kind == 'action' and policy.max_applications is not None and used >= policy.max_applications:
            decision = Decision('stop', f'Automatic remedy {policy.id} exhausted its {policy.max_applications} application(s)')
        decision = replace(decision, policy_id=policy.id)
        trail.append({'policy_id': policy.id, 'outcome': decision.kind, 'reason': decision.reason})
        return decision, trail
    if ctx.when == 'prepare':
        return Decision('continue', 'Native preparation checks completed', policy_id='prepared'), trail
    if ctx.when == 'success':
        return Decision('continue', 'Continue from the accepted checkpoint', policy_id='continue'), trail
    titles = list(dict.fromkeys(f['title'] for p in ctx.native_result.get('passes', [])
                               for f in p.get('diagnostic_findings', []) if f.get('severity') == 'error'))
    reason = '; '.join(titles) or ctx.native_result.get('error') or 'Unrecognized native failure'
    refused = [t['reason'] for t in trail if t['outcome'] == 'ineligible']
    if refused:
        reason += '; no applicable remedy: ' + '; '.join(refused)
    return Decision('stop', reason, policy_id='unhandled'), trail
