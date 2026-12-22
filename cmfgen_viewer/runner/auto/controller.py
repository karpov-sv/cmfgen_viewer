"""Bounded, opt-in main-stage convergence controller.

All tested remedies are selected automatically through auto_policies. This
module owns guarded execution, provisional recovery steps and durable reports.
"""
from dataclasses import dataclass, replace
from functools import partial
from datetime import datetime, timezone
from pathlib import Path
import os
import shutil
import time
import uuid

from .diagnostics import assess, assess_initialization, control_value, number, revisions
from .hydro import NATIVE_CONTROLS, capture_controls, enabled, native_updates
from .rollback import RECOVERY_NAMES, capture_recovery, check_safe_file, restore_recovery
from . import policies
from . import decisions
from ...model.control_files import NATIVE_VADAT_KEY_SPELLINGS, control_occurrences
from ...model.activity import model_mutation_guard, model_run_reservation
from ..native_diagnostics import latest_main_log
from ...model.recovery_files import retire_recovery
from ...model.control_patches import patch_control_text
from ...core.errors import RunnerError
from ...core.file_snapshot import snapshot
from ..recipe import build_run_plan
from ...model.checkpoint_state import read_pointer
from ...core.workflow_permissions import copy_readable, make_readable, mkdir_readable, open_readable, readable_mode
from ...core.file_io import read_tail, write_control_file, write_json_report
from .history import digest
from .main_recommendations import EVIDENCE_FILES
from .native_cycle import allows_full
from .native_events import checkpoint_updates
from .ng import trial_decision
from .population_projection import apply_projection
from .trial_resume import restore_diagnostics, retire

DYNAMIC_NAMES = set(RECOVERY_NAMES) | {'WARNINGS', 'STEQ_VALS'}


def configure_auto(plan, *, cmfgen_root, atomic_root,
                   max_attempts=policies.DEFAULT_MAX_ATTEMPTS,
                   max_iterations=policies.DEFAULT_MAX_ITERATIONS):
    """Attach an explicit policy and budget to a read-only main-stage preview."""
    if plan.get('kind') == 'sequence' and plan.get('stages') == ['main', 'flux']:
        initial = configure_auto(plan['initial_plan'], cmfgen_root=cmfgen_root, atomic_root=atomic_root,
                                 max_attempts=max_attempts, max_iterations=max_iterations)
        result = {**plan, 'initial_plan': initial, 'auto': initial['auto']}
        result['stage_options'] = {**plan['stage_options'], 'automatic_main': {
            'max_attempts': max_attempts, 'max_iterations': max_iterations,
            'policies': initial['auto']['policies']}}
        return result
    if plan.get('kind') or plan.get('stage') != 'main':
        raise RunnerError('--auto supports main or main followed by flux')
    if max_attempts < 2 or max_iterations < 2:
        raise RunnerError('Automatic mode requires at least 2 attempts and 2 total iterations')
    model = Path(plan['model'])
    eps = number(model, 'VADAT', 'EPS_TERM')
    if eps is None or eps <= 0:
        raise RunnerError('--auto requires a positive explicit [EPS_TERM]')
    if (enabled(model, 'FIX_T') and control_value(model, 'IN_ITS', 'DO_T_AUTO', 'F').upper().strip('.') not in {'T', 'TRUE'}
            and not allows_full(model)):
        raise RunnerError('--auto requires variable temperature, IN_ITS [DO_T_AUTO]=T or a reachable IT_SPECIFIER FULL')
    batch = plan['passes'][0]['overrides'].get('NUM_ITS')
    batch = int(batch) if batch is not None else 5
    if batch < 2:
        raise RunnerError('--auto requires at least 2 iterations per batch')
    result = dict(plan)
    reviewed = {r['path'] for r in plan['inputs']}
    result['inputs'] = [*plan['inputs'], *(snapshot(model/n) for n in NATIVE_CONTROLS
                                          if str(model/n) not in reviewed)]
    result['kind'] = 'auto'
    registry = policies.manifest()
    result['auto'] = {'version': 14, 'batch_iterations': batch,
                      'max_attempts': max_attempts, 'max_iterations': max_iterations,
                      'policies': registry,
                      'cmfgen_root': str(Path(cmfgen_root).resolve()),
                      'atomic_root': str(Path(atomic_root).resolve()),
                      'actions': ['continue', *[p['description'] for p in registry]],
                      'excluded': ['source/executable changes', 'depth/moment grid or atomic-data changes',
                                   'manual physical parameter changes', 'LTE reseeding of continuation checkpoints',
                                   'unrestricted safeguard bypass'],
                      'acceptance': 'Two final full, variable-T iterations with fresh BA, native metric and absolute raw corrections below EPS_TERM; scientific quality is reported separately.',
                      'retention': 'Original controls, per-action evidence and one rolling full restart snapshot. Starting N_FIX_BA/FIX_BA are restored after verified convergence; other solver remedies remain installed. Large regenerated caches may be discarded.'}
    return result


def _signature(path):
    info = snapshot(path)
    return (info['exists'], info.get('size'), info.get('sha256')) if info.get('sha256') else info


def _action(model, journal, actions, kind, reason, changes=None, caches=(), *, policy_id='',
            evidence=None, preserve_caches=False, reversible_trial=False):
    """One journaled, reversible control action. Cache removals are whitelisted."""
    folder = journal / f'action-{len(actions)+1:03d}'
    mkdir_readable(folder)
    record = {'kind': kind, 'policy_id': policy_id, 'reason': reason, 'changes': changes or {},
              'retired_caches': [], 'status': 'planned', 'directory': str(folder)}
    record['evidence'] = evidence or {}
    if reversible_trial:
        # Record provisional ownership before any staging/receipt/control write
        # can fail, so final rollback can also journal an aborted action.
        record['reversible_trial'] = True
    if preserve_caches and set(caches) - {'EDDFACTOR', 'EDDFACTOR_INFO'}:
        raise RunnerError('Only diagnosed radiation caches may be preserved by an automatic action')
    actions.append(record)
    write_json_report(folder/'action.json', record)
    rendered = {}
    for name, values in (changes or {}).items():
        if name == 'HYDRO_DEFAULTS':
            fresh_seed = (evidence or {}).get('fresh_seed_required') is True
            wanted = {'N_ITS': '1', 'ITS_DONE': '0'} if fresh_seed else {'N_ITS': '1'}
            done = number(model, name, 'ITS_DONE')
            if (kind != 'startup_hydro' or values != wanted or
                    number(model, name, 'N_ITS') != 0 or done is None or
                    done < 0 or done != int(done) or (not fresh_seed and done != 0) or
                    number(model, name, 'STRT_ITS') != 2):
                raise RunnerError('Unsupported automatic hydro-schedule change')
        elif name == 'MODEL_SPEC':
            # Only the diagnosed diagonal fallback may change the BA band count.
            if (kind != 'diagonal_solution' or values != {'NUM_BNDS': '3'} or
                    number(model, name, 'NUM_BNDS') != 1):
                raise RunnerError('Unsupported automatic MODEL_SPEC change')
        elif name not in {'VADAT', 'ADJUST_CORRECTIONS'}:
            raise RunnerError('Unsupported automatic control target')
        path = model/name
        check_safe_file(path)
        text = path.read_text() if path.exists() else ''
        rows = control_occurrences(text)
        if any(len(v)>1 for v in rows.values()):
            raise RunnerError(f'Ambiguous controls in {name}; automatic changes refused')
        if path.exists():
            copy_readable(path, folder/name)
        # Policy keys are normalized for lookup, but native RD_STORE is
        # case-sensitive. Repair an earlier uppercase spelling as well as
        # writing the correct spelling when this optional row is absent.
        spellings = NATIVE_VADAT_KEY_SPELLINGS if name == 'VADAT' else None
        rendered[name] = patch_control_text(text, values, key_spellings=spellings).encode()
    for name in caches:
        if (name not in {'BAMAT', 'BAMATPNT', 'EDDFACTOR', 'EDDFACTOR_INFO'} and
                not (name == 'GREY_SCL_FAC_IN' and kind == 'inherited_grey_scaling')):
            raise RunnerError('Unsupported automatic cache retirement')
        path = model/name
        check_safe_file(path)
        if preserve_caches:
            import hashlib
            key = 'sha256' if name == 'EDDFACTOR' else 'info_sha256'
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                for block in iter(lambda: stream.read(1024*1024), b''):
                    digest.update(block)
            if digest.hexdigest() != (evidence or {}).get(key):
                raise RunnerError('Radiation cache changed after diagnosis; preserving current files for review')
    if kind == 'localized_population_projection':
        record['checkpoint_projection'] = apply_projection(model, (evidence or {})['projection'])
        write_json_report(folder/'action.json', record)
    if kind in {'bounded_ng', 'global_ng'}:
        from .ng import mark_attempt
        if kind == 'global_ng':
            from .global_ng import apply
        else:
            from .bounded_ng import apply
        proposal = (evidence or {})['proposal']
        if kind == 'global_ng':
            mark_attempt(model, proposal, folder, global_trial=True)
        else:
            mark_attempt(model, proposal, folder)
        record['checkpoint_ng'] = apply(model, proposal)
        write_json_report(folder/'action.json', record)
    for name in caches:
        path = model/name
        if path.exists():
            record['retired_caches'].append(snapshot(path))
            write_json_report(folder/'action.json', record)
            if preserve_caches:
                # .bak also survives the ordinary recovery-compaction policy.
                # Rename within the model filesystem; do not duplicate a large
                # cache or replace it with the runner's bounded log excerpt.
                destination = folder/(name + '.bak')
                path.rename(destination)
                make_readable(destination)
                record.setdefault('preserved_caches', {})[name] = str(destination)
            else:
                retire_recovery(path, folder/name)
    for name, data in rendered.items():
        path = model/name
        write_control_file(path, data, readable_mode(path.stat().st_mode if path.exists() else 0o644))
    record['status'] = 'applied'
    write_json_report(folder/'action.json', record)
    return record


def _issue_report(journal, plan, result, native_result):
    """Leave a bounded, reproducible handoff for debugging the next missing rule."""
    report = {'schema_version': 1, 'model': plan['model'], 'status': result['status'],
              'reason': result.get('reason'), 'policies': plan['auto']['policies'],
              'executable': plan['executable_snapshot'],
              'recovery_directory': result['recovery_directory'],
              'preparation': result.get('preparation'),
              'provisional_recovery_rolled_back': result.get('provisional_recovery_rolled_back'),
              'restored_checkpoint': result.get('restored_checkpoint'),
              'attempts': [{k: a[k] for k in ('attempt', 'phase', 'status', 'journal',
                            'decision', 'policy_evaluations', 'validation_error', 'optimization_rejected',
                            'performance_trial', 'checkpoint_restored', 'verification_pending', 'initialization_only',
                            'verification_reason', 'verification_full_steps', 'provisional_checkpoint_discarded') if k in a}
                           for a in result['attempts']],
              'last_native_result': {'status': (native_result or {}).get('status'),
                  'error': (native_result or {}).get('error'),
                  'passes': [{k: p[k] for k in ('status', 'returncode', 'problems',
                              'diagnostic_findings', 'diagnostic_tail') if k in p}
                             for p in (native_result or {}).get('passes', [])]}}
    write_json_report(journal/'issue.json', report)
    with open_readable(journal/'issue.md', 'w') as stream:
        stream.write(f"# Automatic main run: {result['status']}\n\n{result.get('reason', '')}\n\n"
                     f"Model: {plan['model']}\n\nRecovery: {result['recovery_directory']}\n\n"
                     + (f"Provisional recovery {result['provisional_recovery_rolled_back']} rolled back; "
                        f"restored checkpoint: {result.get('restored_checkpoint')}.\n\n"
                        if result.get('provisional_recovery_rolled_back') else '') +
                     "The structured issue.json contains the native failure evidence and policy decisions. "
                     "plan.json records the reviewed inputs, executable and work limits. Each attempt's "
                     "journal retains its native logs. A new remedy should reproduce this issue, "
                     "define its eligibility and verification, and add regression tests before registration.\n")
    result['issue_report'] = str(journal/'issue.json')


@dataclass
class _Attempt:
    """Values of one automatic attempt, shared by its phases."""
    attempt: int
    step: object = None
    initializing_only: bool = False
    phase: str = ''
    batch: int = 0
    native: dict | None = None
    before: dict | None = None
    controls_before: dict | None = None
    solution_offset: int = 0
    entry: dict | None = None
    text: str = ''
    adopted: dict | None = None
    clean_stop: bool = False
    failure: dict | None = None
    evidence: dict | None = None
    verification_waiting: bool = False
    decision: object = None
    trail: list | None = None


class _AutoRun:
    """One automatic main-stage run: shared state, guarded helpers and the attempt phases.

    Phase methods of an attempt return True to end the attempt loop, False to
    continue with the next attempt, or None to go on to the next phase.
    """

    def __init__(self, plan, emit, stop_requested, *, run_id, journal, originals, original_controls,
                 expected, owned_links, recovery, result):
        self.plan, self.emit, self.stop_requested = plan, emit, stop_requested
        self.model = Path(plan['model'])
        self.options = plan['auto']
        self.batch_iterations = self.options['batch_iterations']
        self.run_id, self.journal, self.originals = run_id, journal, originals
        self.original_controls, self.expected, self.owned_links = original_controls, expected, owned_links
        self.recovery, self.result = recovery, result
        self.history = []
        self.prior_actions = []
        self.attempt_start = 1
        self.initializing = True
        self.base_phase = 'iterate'
        self.pending = None
        self.trial_resume_state = None
        self.step_index = 0
        self.verification_anchor = None
        self.verification_history = []
        self.native_result = None
        self.working = None
        self.working_root = self.journal/'provisional'
        self.deadline = time.monotonic()+self.plan['timeout'] if self.plan.get('timeout') is not None else None

    def event(self, kind, **values):
        item = {'event': kind, 'run_id': self.run_id, 'time': datetime.now(timezone.utc).isoformat(),
                'stage': 'main', **values}
        with open_readable(self.journal/'events.jsonl', 'a') as stream:
            import json
            stream.write(json.dumps(item, allow_nan=False)+'\n')
        if self.emit:
            self.emit(item)

    def check_inputs(self, *, native_setup=False):
        for path, target in self.owned_links.items():
            if not path.is_symlink() or os.readlink(path) != target:
                raise RunnerError(f'Input link changed during automatic execution: {path}; preserving the edit')
        if snapshot(Path(self.plan['executable'])) != self.plan['executable_snapshot']:
            raise RunnerError('Executable changed during automatic execution; review before continuing')
        for path, signature in self.expected.items():
            if native_setup and path.name in DYNAMIC_NAMES:
                continue  # Native temporary controls are restored before the outer check.
            if _signature(path) != signature:
                raise RunnerError(f'Input changed during automatic execution: {path}; preserving the edit')

    def action(self, decision):
        with model_mutation_guard(self.model, RunnerError):
            self.check_inputs()
            if decision.action == 'global_ng' and decision.reversible_trial:
                from . import trial_resume as auto_trial_resume
                try:
                    self.trial_resume_state = auto_trial_resume.begin(self.model, self.plan, decision, self.recovery, self.journal)
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    self.event('auto_trial_resume_unavailable', reason=str(exc))
            if decision.action in {'localized_population_projection', 'bounded_ng', 'global_ng'} and (
                    self.pending is not decision or not decision.steps):
                raise RunnerError('Checkpoint mutation must be a provisional recovery procedure')
            record = _action(self.model, self.journal, self.result['actions'], decision.action, decision.reason,
                             decision.changes, decision.caches, policy_id=decision.policy_id,
                             evidence=decision.evidence, preserve_caches=decision.preserve_caches,
                             reversible_trial=decision.reversible_trial)
            if not decision.steps and self.pending is None:
                self.recovery = capture_recovery(self.model, self.journal, self.recovery)
            for path in self.expected:
                self.expected[path] = _signature(path)
        write_json_report(self.journal/'result.json', self.result)
        self.event('auto_action', action=record)

    def restore(self, source=None):
        restore_recovery(self.model, source or self.recovery, report_directory=self.journal)
        for name in (*NATIVE_CONTROLS, 'ADJUST_CORRECTIONS'):
            self.expected[self.model/name] = _signature(self.model/name)

    def finish_trial(self, decision, outcome, reason=''):
        record = next((a for a in reversed(self.result['actions'])
                       if a.get('policy_id') == decision.policy_id and a.get('reversible_trial')), None)
        if record is None:
            return  # Even creating the action directory may have failed.
        record.update(trial_outcome=outcome, trial_reason=reason)
        write_json_report(Path(record['directory'])/'action.json', record)

    def remember(self, native, *, locked=False):
        from . import history as auto_history
        from contextlib import nullcontext
        try:
            with nullcontext() if locked else model_mutation_guard(self.model, RunnerError):
                self.check_inputs()
                if (self.history and self.native_result is not None and
                        not auto_history.inputs_unchanged(self.model, native, self.native_result['journal'],
                            ignore=('VADAT', 'IN_ITS'), require_complete=False)):
                    raise RunnerError('Run-start source inputs or dependencies changed; history not promoted')
                auto_history.save(self.model, native, self.history, self.prior_actions+self.result['actions'], self.journal)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.event('auto_history_unavailable', reason=str(exc))

    def retire_trial_resume(self):
        try:
            retire(self.model)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            self.event('auto_trial_resume_unavailable', reason=str(exc))

    def context(self, a, when, outcome=None):
        """Policy context for an attempt; the outcome defaults to the attempt's native result."""
        outcome = self.native_result if outcome is None else outcome
        return decisions.Context(self.model, when, a.native, outcome, a.before, a.evidence,
            self.history, a.phase if self.pending else self.base_phase, self.result['actions'], a.text,
            self.original_controls, self.options['max_iterations']-self.result['iterations_used'],
            self.options['max_attempts']-a.attempt, self.prior_actions)

    def prepare(self):
        """Apply every applicable preparation decision before the first native attempt.

        Preparation policies are single-use and stop matching once applied, so
        this repeats at most once per policy until none acts.
        """
        for _ in range(sum(p.when == 'prepare' for p in policies.POLICIES) + 1):
            with model_mutation_guard(self.model, RunnerError):
                self.check_inputs()
                preparation, trail = policies.choose(decisions.Context(
                    self.model, 'prepare', self.plan, {}, {}, {}, [], 'iterate', self.result['actions'], ''))
                record = {'decision': preparation.summary(), 'policy_evaluations': trail}
                self.result['preparation'] = record
                self.result.setdefault('preparations', []).append(record)
            self.event('auto_preparation', **record)
            if preparation.kind == 'stop':
                raise RunnerError(preparation.reason)
            if preparation.kind == 'continue':
                return
            if preparation.kind != 'action':
                raise RunnerError('Unsupported automatic preparation decision')
            self.action(preparation)
        raise RunnerError('Automatic preparation did not settle')

    def resume_trial(self):
        """Resume completed pairs of an interrupted global Ng trial, if one is offered."""
        if not (self.stop_requested is not None and self.stop_requested()):
            from . import trial_resume as auto_trial_resume
            with model_mutation_guard(self.model, RunnerError):
                self.check_inputs()
                offer = auto_trial_resume.load(self.model, self.plan)
                if offer['usable']:
                    value = offer['state']
                    self.pending = replace(trial_decision(value['baseline'], global_trial=True), policy_id='global_ng')
                    self.step_index = value['completed_pairs']
                    self.trial_resume_state = value
                    # Own rollback before restoring even the first byte.
                    record = {'kind': 'global_ng', 'policy_id': 'global_ng', 'reversible_trial': True,
                              'directory': str(self.journal/f'action-{len(self.result["actions"])+1:03d}'), 'evidence': value['baseline'],
                              'reason': 'Resume completed provisional verification pairs'}
                    self.result['actions'].append(record)
                    write_json_report(self.journal/'result.json', self.result)
                    try:
                        decision, applied, self.trial_resume_state = auto_trial_resume.activate(self.model, self.plan, value, self.journal,
                            action_directory=record['directory'])
                    except BaseException:
                        for path in self.expected:
                            if (path.name in RECOVERY_NAMES and
                                    digest(path) == value['candidate_hashes'].get(path.name)):
                                self.expected[path] = _signature(path)
                        raise
                    record.update(applied)
                    for path in self.expected:
                        self.expected[path] = _signature(path)
                    self.initializing = False
                    self.result['resumed_trial'] = {'policy_id': 'global_ng', 'completed_pairs': self.step_index,
                                              'remaining_full_solves': 6-2*self.step_index,
                                              'source': value['owner']}
                    write_json_report(self.journal/'result.json', self.result)
                    self.event('auto_trial_resumed', **self.result['resumed_trial'])
                    self.event('auto_action', action=record)
                elif (self.model/'.cmfgen-runs'/auto_trial_resume.NAME).exists():
                    self.event('auto_trial_resume_unavailable', reason=offer['reason'])

    def resume_history(self):
        """Reuse accepted restart history, refreshing radiation diagnostics when required."""
        from ..run import run_plan
        if self.pending is None and not (self.stop_requested is not None and self.stop_requested()):
            from . import history as auto_history
            with model_mutation_guard(self.model, RunnerError):
                self.check_inputs()
                resumed = auto_history.load(self.model, self.plan, exclude=self.journal)
            self.result['restart_history'] = {k: v for k, v in resumed.items() if k not in {'history', 'actions'}}
            self.event('auto_restart_history', **self.result['restart_history'])
            if resumed['usable']:
                self.history, self.prior_actions = resumed['history'], resumed['actions']
                if self.history and resumed.get('refresh_required'):
                    refresh = build_run_plan(self.model, stage='main',
                        cmfgen_root=Path(self.options['cmfgen_root']), atomic_root=Path(self.options['atomic_root']),
                        iterations=1, threads=self.plan.get('threads'), memory_mib=self.plan.get('memory_mib'),
                        no_core_dumps=self.plan.get('no_core_dumps', False),
                        timeout=max(.001, self.deadline-time.monotonic()) if self.deadline else None)
                    refresh['restart_history_probe'] = True
                    self.attempt_start = 2  # Radiation-only work still spends one native attempt.
                    refreshed = run_plan(refresh, self.emit, diagnose_main=False, stop_requested=self.stop_requested)
                    self.result['restart_history']['refresh'] = refreshed
                    with model_mutation_guard(self.model, RunnerError):
                        self.check_inputs()
                        if (refreshed['status'] != 'succeeded' or
                                refreshed.get('startup_observed', {}).get('mode') != 'continuation'):
                            self.restore()
                            self.history = []
                            self.result['restart_history'].update(usable=False, reason='Radiation refresh failed; use fresh ordinary evidence')
                            if refreshed['status'] in {'cancelled', 'timeout', 'stopped'}:
                                self.result.update(status=refreshed['status'],
                                              reason='Restart diagnostic refresh interrupted; accepted checkpoint restored')
                        else:
                            self.recovery = capture_recovery(self.model, self.journal, self.recovery)
                            self.remember(self.plan, locked=True)
                if self.history and self.result['status'] == 'running':
                    diagnostic_only = resumed.get('diagnostic_only', False)
                    with model_mutation_guard(self.model, RunnerError):
                        self.check_inputs()
                        startup_ctx = decisions.Context(self.model, 'success', self.plan, {}, {}, self.history[-1], self.history,
                            'iterate', self.result['actions'], read_tail(self.model/'OUTGEN', 32*1024**2), self.original_controls,
                            self.options['max_iterations'], self.options['max_attempts']-(self.attempt_start-1), self.prior_actions,
                            diagnostic_only=diagnostic_only)
                        decision, trail = policies.choose(startup_ctx)
                    # Imported remedies must have bound measurements and
                    # keep changes provisional until native local checks.
                    portable_remedy = decision.steps and (
                        (decision.policy_id == decision.action == 'localized_population_projection' and
                         decision.evidence.get('projection', {}).get('cycle_evidence')) or
                        (decision.policy_id == decision.action == 'population_relaxation' and
                         decision.evidence.get('population_cycle', {}).get('iterations')) or
                        (decision.policy_id in {'superlevel_temperature', 'local_relaxation'} and
                         decision.evidence.get('temperature_iterations')) or
                        (decision.policy_id == decision.action == 'population_bootstrap' and
                         decision.evidence.get('increase_iterations')) or
                        (decision.policy_id == decision.action == 'stalled_transfer_refinement' and
                         decision.evidence.get('stall_iterations')))
                    deferred = diagnostic_only and decision.kind == 'action' and not portable_remedy
                    self.result['startup_diagnosis'] = {'decision': decision.summary(), 'policy_evaluations': trail}
                    if deferred:
                        self.result['startup_diagnosis']['deferred_reason'] = 'Collect fresh local-build evidence before applying a remedy'
                    self.event('auto_startup_diagnosis', **self.result['startup_diagnosis'])
                    if diagnostic_only:
                        self.history = []
                    if self.stop_requested is not None and self.stop_requested():
                        self.result.update(status='stopped', reason='Clean stop after restart diagnosis; no remedy applied')
                    elif decision.kind == 'stop':
                        self.result.update(status='needs_review', reason=decision.reason)
                    elif decision.kind == 'action' and not deferred:
                        if (sum(s.iterations for s in decision.steps) > self.options['max_iterations'] or
                                len(decision.steps) > self.options['max_attempts']-(self.attempt_start-1)):
                            raise RunnerError('Insufficient restart budget for the selected remedy')
                        if decision.steps:
                            self.pending, self.step_index = decision, 0
                        self.action(decision)
                        if decision.batch_iterations is not None:
                            self.batch_iterations = decision.batch_iterations
                        self.history = []
                        if not decision.steps:
                            self.base_phase = decision.next_phase
                    elif not deferred and decision.kind != 'continue':
                        raise RunnerError('Historical evidence cannot certify convergence')

    def plan_attempt(self, a):
        """Choose the attempt's step, phase and batch, or end the loop when no budget remains."""
        if self.result['status'] != 'running':
            return True
        if self.stop_requested is not None and self.stop_requested():
            self.result.update(status='stopped', reason='Clean stop requested; no further automatic attempts')
            return True
        a.step = self.pending.steps[self.step_index] if self.pending else None
        a.initializing_only = bool(a.step and a.step.initialization_only)
        a.phase = a.step.name if a.step else self.base_phase
        remaining = self.options['max_iterations']-self.result['iterations_used']
        minimum = sum(s.iterations for s in self.pending.steps[self.step_index:]) if self.pending else (2 if self.base_phase == 'verify' else 1)
        attempts_needed = len(self.pending.steps)-self.step_index if self.pending else 1
        if remaining < minimum or self.options['max_attempts']-a.attempt+1 < attempts_needed:
            self.result.update(status='limit_reached', reason='Insufficient budget to complete the pending recovery or verification')
            return True
        if self.deadline is not None and time.monotonic() >= self.deadline:
            self.result.update(status='timeout', reason='Shared automatic execution timeout reached')
            return True
        requested = a.step.iterations if a.step else (3 if self.base_phase == 'verify' else self.batch_iterations)
        a.batch = min(requested, remaining)

    def prepare_native(self, a):
        """Build the attempt's native plan and capture the evidence baseline."""
        with model_mutation_guard(self.model, RunnerError):
            self.check_inputs()
            step_options = a.step.native_options if a.step else {}
            if set(step_options) - {'hydro_recovery_probe', 'hydro_seed_probe', 'lte_initialization', 't_exc', 'pop_initialization', 'population_recovery_probe', 'opacity_lte_seed', 'lte_structure_seed', 'global_ng_probe'}:
                raise RunnerError('Recovery step requested unsupported native options')
            kwargs = {key: self.plan.get(key) for key in ('threads', 'memory_mib', 'no_core_dumps')}
            a.native = build_run_plan(self.model, stage='test' if a.initializing_only else 'main', cmfgen_root=Path(self.options['cmfgen_root']),
                atomic_root=Path(self.options['atomic_root']), iterations=None if a.initializing_only else a.batch,
                opacity_lte_seed=bool(step_options.get('opacity_lte_seed')),
                lte_structure_seed=bool(step_options.get('lte_structure_seed')),
                fresh_start=bool(self.initializing and self.plan.get('fresh_start')),
                lte_initialization=bool(step_options.get('lte_initialization',
                    self.initializing and (self.plan.get('initialization') or {}).get('method') == 'LTE')),
                pop_initialization=bool(step_options.get('pop_initialization',
                    self.initializing and (self.plan.get('initialization') or {}).get('method') == 'POP')),
                t_exc=step_options.get('t_exc', (self.plan.get('initialization') or {}).get('t_exc', 1.0)),
                timeout=max(0.001, self.deadline-time.monotonic()) if self.deadline is not None else None,
                **kwargs)
            if not a.native['ready']:
                self.result.update(status='preflight_failed', reason='; '.join(a.native['errors']))
                return True
            if 'hydro_recovery_probe' in step_options:
                a.native['hydro_recovery_probe'] = step_options['hydro_recovery_probe']
            if step_options.get('hydro_seed_probe'):
                a.native['hydro_seed_probe'] = True
            if step_options.get('population_recovery_probe'):
                a.native['population_recovery_probe'] = True
            if step_options.get('global_ng_probe'):
                a.native['global_ng_probe'] = step_options['global_ng_probe']
            a.before = {name: snapshot(self.model/name) for name in EVIDENCE_FILES}
            if self.pending and self.pending.policy_id == 'population_bootstrap':
                from ..checkpoint_physics import checkpoint_physics
                a.before['checkpoint_physics'] = checkpoint_physics(self.model)
            elif self.pending and self.pending.policy_id == 'population_guard':
                from ..checkpoint_physics import checkpoint_physics
                a.before['checkpoint_physics'] = checkpoint_physics(self.model)
            elif a.native['restart']['mode'] == 'continuation':
                from .recovery import repaired_runtime
                if repaired_runtime(a.native):
                    from ..checkpoint_physics import checkpoint_physics
                    try:
                        a.before['checkpoint_physics'] = checkpoint_physics(self.model)
                    except (OSError, ValueError):
                        pass  # Unknown atomic/layout metadata cannot authorize guard recovery.
            if a.step and a.step.repeat_on_native_fallback:
                if 'checkpoint_physics' not in a.before:
                    raise RunnerError('Repeatable verification lacks a physical baseline')
                if self.verification_anchor is None:
                    self.verification_anchor = a.before['checkpoint_physics']
                a.before['checkpoint_physics'] = self.verification_anchor
            a.controls_before = capture_controls(self.model)
            a.solution_offset = (self.model/'STEQ_VALS').stat().st_size if (self.model/'STEQ_VALS').exists() else 0
            if self.pending:
                mkdir_readable(self.working_root, exist_ok=True)
                self.working = capture_recovery(self.model, self.working_root, self.working)

    def execute(self, a):
        """Run the native plan, adopting reviewed links and forwarding progress."""
        from ..run import run_plan
        self.event('auto_attempt', attempt=a.attempt, phase=a.phase, requested_iterations=a.batch,
              **({'initialization_only': True} if a.initializing_only else {}))
        write_json_report(self.journal/f'attempt-{a.attempt:03d}-plan.json', a.native)
        self.result['iterations_used'] += a.batch
        write_json_report(self.journal/'result.json', self.result)
        last_progress = None

        def forward(item):
            nonlocal last_progress
            if item['event'] == 'runner_links_ready':
                # Adopt only the links this reviewed native plan has just
                # installed, before any solver code or caller callback runs.
                for link in a.native['links']:
                    path = self.model/link['name']
                    if path not in self.expected:
                        continue
                    if not path.is_symlink() or os.readlink(path) != link['target']:
                        raise RunnerError(f'Reviewed runner link was not installed: {path}')
                    self.owned_links[path] = link['target']
                    self.expected[path] = _signature(path)
                self.check_inputs(native_setup=True)  # Only source-file edits are checked during temporary overrides.
            if self.emit:
                self.emit({**item, 'auto_attempt': a.attempt, 'auto_phase': a.phase})
            if item['event'] == 'progress' and item.get('current') != last_progress:
                last_progress = item.get('current')
                self.event('auto_observation', attempt=a.attempt, progress=item)

        self.native_result = run_plan(a.native, forward, diagnose_main=False, stop_requested=self.stop_requested)
        a.entry = {'attempt': a.attempt, 'phase': a.phase, 'requested_iterations': a.batch,
                 'charged_iterations': a.batch, 'status': self.native_result['status'],
                 'journal': self.native_result['journal']}
        if a.initializing_only:
            a.entry['initialization_only'] = True
        self.result['attempts'].append(a.entry)
        write_json_report(self.journal/'result.json', self.result)

    def evaluate(self, a):
        """Adopt native control updates, then assess the attempt or diagnose its failure."""
        context = partial(self.context, a)
        with model_mutation_guard(self.model, RunnerError):
            a.text = latest_main_log(read_tail(self.model/'OUTGEN', 32*1024*1024))
            observed = self.native_result.get('startup_observed', {})
            process_text = '\n'.join(read_tail(Path(p['log']), 32*1024*1024)
                                     for p in self.native_result.get('passes', []) if p.get('log'))
            iteration_overrides = dict(a.native['passes'][0]['overrides'])
            if a.native.get('population_recovery_probe'):
                iteration_overrides.update(DO_LAM_IT='T', DO_LAM_AUTO='F', DO_T_AUTO='F', DO_GT_AUTO='F')
            if a.native.get('global_ng_probe'):
                iteration_overrides.update(DO_LAM_IT='F', DO_LAM_AUTO='F', DO_T_AUTO='F', DO_GT_AUTO='F')
            a.adopted = native_updates(self.model, a.text, a.controls_before, process_text=process_text,
                iteration_overrides=iteration_overrides,
                fresh_start=a.native['restart']['mode'] == 'fresh' and observed.get('mode') == 'fresh')
            if a.adopted:
                a.entry['native_control_updates'] = a.adopted
                for name in a.adopted:
                    self.expected[self.model/name] = _signature(self.model/name)
            self.check_inputs()
            a.clean_stop = self.native_result['status'] in {'succeeded', 'stopped'} and (
                self.native_result['status'] == 'stopped' or (self.stop_requested is not None and self.stop_requested()))
            if a.clean_stop and self.pending:
                a.entry['checkpoint_restored'] = True
                self.result.update(status='stopped', reason='Clean stop during provisional recovery; conservative checkpoint restored')
                return True  # Finally rolls back the entire unfinished recipe.
            a.failure = self.native_result if self.native_result['status'] not in (
                {'succeeded', 'stopped', 'tested'} if a.initializing_only else {'succeeded', 'stopped'}) else None
            a.evidence = {}
            a.verification_waiting = False

            if a.failure is None:
                try:
                    observed = self.native_result['passes'][-1].get('startup_observed', {})
                    if a.native['restart']['mode'] == 'continuation' and observed.get('mode') != 'continuation':
                        raise RunnerError('Native continuation was not confirmed')
                    if a.initializing_only:
                        a.evidence = assess_initialization(self.model, self.native_result, a.before)
                    else:
                        transitions = (a.adopted.get('VADAT') or {}).get('native_transitions', [])
                        updates = checkpoint_updates(self.model, a.text,
                            grids=(a.adopted.get('ADJUST_R_DEFAULTS') or {}).get('grid_revisions', []),
                            grey_release=('fixed_j_release' in transitions and
                                control_value(self.model, 'IN_ITS', 'DO_GT_AUTO', 'T').upper().strip('.') in {'T', 'TRUE'}))
                        a.evidence = assess(self.model, self.native_result, a.before, a.solution_offset, a.batch,
                                          hydro_revisions=revisions(a.text), checkpoint_events=updates)
                    if ((a.adopted.get('VADAT') or {}).get('xray_normalization') or
                            (a.adopted.get('VADAT') or {}).get('native_transitions')):
                        a.evidence.update(candidate=False, fresh_verified=False, population_cycle=None, source_changed=True)
                        self.history = []  # Raw requests across different X-ray sources are not a trend.
                    # Charge measured work once, even if a later remedy
                    # validator rejects this provisional checkpoint.
                    self.result['iterations_used'] += a.evidence['iterations']-a.batch
                    a.entry['charged_iterations'] = a.evidence['iterations']
                    if a.evidence['iterations'] > a.batch:
                        a.entry['native_iteration_extension'] = {
                            'reason': 'Native iteration schedule extended the requested batch',
                            'requested': a.batch, 'actual': a.evidence['iterations']}
                        self.event('auto_native_extension', attempt=a.attempt, **a.entry['native_iteration_extension'])
                        if self.result['iterations_used'] > self.options['max_iterations']:
                            a.entry.update(evidence=a.evidence, checkpoint_restored=True)
                            self.restore()
                            self.result.update(status='limit_reached',
                                          reason='Native execution exceeded the shared automatic iteration budget')
                            return True
                    if a.step:
                        a.entry.update(a.step.validate(context('success')) or {})
                except decisions.VerificationPending as exc:
                    if not a.step or not a.step.repeat_on_native_fallback:
                        raise RunnerError('Unexpected deferred recovery verification') from exc
                    a.verification_waiting = True
                    a.entry.update(exc.checks)
                    a.entry.update(verification_pending=True, verification_reason=str(exc))
                except decisions.TrialRejected as exc:
                    if not self.pending or not self.pending.reversible_trial:
                        raise
                    self.restore()
                    self.finish_trial(self.pending, 'rejected', str(exc))
                    if self.pending.policy_id == 'global_ng':
                        if self.trial_resume_state is not None:
                            restore_diagnostics(self.model, self.trial_resume_state)
                        self.retire_trial_resume()
                    a.entry.update(evidence=a.evidence, optimization_rejected=str(exc), checkpoint_restored=True,
                        decision=decisions.Decision('continue', 'Performance trial rejected; conservative checkpoint restored',
                                                  policy_id=self.pending.policy_id).summary())
                    self.pending = None
                    self.base_phase = 'iterate'
                    self.history = []
                    self.remember(a.native, locked=True)
                    write_json_report(self.journal/'result.json', self.result)
                    self.event('auto_performance_trial', outcome='rejected', attempt=a.attempt, reason=str(exc))
                    return False
                except (OSError, ValueError) as exc:
                    a.failure = {**self.native_result, 'status': 'invalid_evidence', 'error': str(exc)}
                    a.entry['validation_error'] = str(exc)
            if a.failure is not None:
                if self.native_result['status'] in {'cancelled', 'timeout'}:
                    self.restore()
                    a.entry['checkpoint_restored'] = True
                    self.result.update(status=self.native_result['status'], reason='Native attempt interrupted; stable restart restored')
                    return True
                if self.stop_requested is not None and self.stop_requested():
                    self.restore()
                    a.entry['checkpoint_restored'] = True
                    self.result.update(status='needs_review', reason='Clean stop could not validate native output; stable restart restored')
                    return True
                a.decision, a.trail = policies.choose(context('failure', a.failure))
                if self.pending and a.decision.steps:
                    a.decision = decisions.Decision('stop', 'Nested multi-step recovery is unsupported; '
                        f'{self.pending.policy_id} failed at {a.step.name}', policy_id=a.decision.policy_id)
                a.entry['decision'] = a.decision.summary()
                a.entry['policy_evaluations'] = a.trail
                if a.decision.retain_failed_checkpoint and a.decision.kind == 'action' and not self.pending:
                    a.entry['checkpoint_provisional'] = True
                elif self.pending and a.decision.kind == 'action':
                    # A known simple fix (e.g. stale radiation cache)
                    # retries this step, without repeating the guard-off
                    # bridge or committing the provisional atmosphere.
                    self.restore(self.working)
                    a.entry['restored_state'] = 'recovery_step'
                else:
                    self.restore()
                a.entry['checkpoint_restored'] = not a.entry.get('checkpoint_provisional', False)
            else:
                a.entry['evidence'] = a.evidence
                if self.pending and self.pending.policy_id == 'global_ng' and self.trial_resume_state is not None and self.step_index < 2:
                    from . import trial_resume as auto_trial_resume
                    try:
                        self.trial_resume_state = auto_trial_resume.save_pair(self.model, self.plan, self.trial_resume_state,
                            self.step_index+1, a.evidence, self.journal, self.result['actions'][-1])
                        self.event('auto_trial_pair_saved', completed_pairs=self.step_index+1,
                              checkpoint=a.evidence['checkpoint'])
                    except (OSError, ValueError) as exc:
                        self.event('auto_trial_resume_unavailable', reason=str(exc))
                # A multi-step remedy remains provisional until ALL
                # validators pass. One baseline covers the entire recipe.
                if not self.pending or (self.step_index == len(self.pending.steps)-1 and not a.verification_waiting):
                    self.recovery = capture_recovery(self.model, self.journal, self.recovery)
                self.initializing = False

    def after_success(self, a):
        """Record a successful attempt and choose the next decision."""
        context = partial(self.context, a)
        if a.clean_stop:
            if not any(a.evidence.get(k) for k in ('hydro_revisions', 'ng_accelerations', 'checkpoint_updates', 'source_changed')):
                self.history.append(a.evidence)
            else:
                self.history = []
            self.remember(a.native)
            self.result.update(status='stopped', reason='Clean stop requested; completed checkpoint retained',
                          final_checkpoint=a.evidence['checkpoint'])
            return True
        if a.verification_waiting:
            if a.evidence['hydro_revisions'] or a.evidence.get('checkpoint_updates') or a.evidence.get('source_changed') or a.evidence.get('ng_accelerations'):
                self.verification_history = []
            else:
                self.verification_history.append(a.evidence)
            diagnosis = policies.pending_verification_check(
                replace(context('success'), history=self.verification_history))
            if diagnosis:
                a.entry['decision'] = diagnosis.summary()
                self.result.update(status='needs_review', reason=diagnosis.reason)
                self.event('auto_decision', attempt=a.attempt, decision=diagnosis.summary(), evaluations=[])
                return True
            write_json_report(self.journal/'result.json', self.result)
            self.event('auto_verification_pending', attempt=a.attempt, phase=a.phase,
                  checkpoint=a.evidence['checkpoint'], reason=a.entry['verification_reason'])
            return False
        completed_global_trial = False
        if self.pending:
            self.verification_anchor = None
            self.verification_history = []
            self.step_index += 1
            if self.step_index == len(self.pending.steps):
                completed_global_trial = self.pending.policy_id == 'global_ng'
                a.entry['recovery_verified'] = self.pending.policy_id
                if self.pending.reversible_trial:
                    self.finish_trial(self.pending, 'accepted')
                    if self.pending.policy_id == 'global_ng':
                        self.retire_trial_resume()
                    self.event('auto_performance_trial', outcome='accepted', attempt=a.attempt,
                          reason='Guarded performance adjustment passed')
                self.pending = None
                self.base_phase = 'iterate'
                self.history = []  # Do not mix correction trends across a recovery.
        if a.initializing_only:
            self.history = []  # An initialized checkpoint is not a solved batch.
            write_json_report(self.journal/'result.json', self.result)
            self.event('auto_initialized', attempt=a.attempt, phase=a.phase,
                  checkpoint=a.evidence['checkpoint'],
                  reason='Initialized a positive, charge-conserving checkpoint; no radiation iterations performed')
            return False
        if completed_global_trial:
            self.history = []  # Global trial solves are not post-trial ordinary observations.
        elif a.evidence.get('checkpoint_updates') or a.evidence.get('ng_accelerations'):
            self.history = []
            self.event('auto_history_reset', attempt=a.attempt, checkpoint_updates=a.evidence.get('checkpoint_updates', []),
                  reason='Native checkpoint update; correction trends restart with subsequent batches')
        elif a.evidence['hydro_revisions']:
            self.history = []  # Mixed pre/post-hydro vectors are not a trend baseline.
            self.event('auto_history_reset', attempt=a.attempt, hydro_revisions=a.evidence['hydro_revisions'],
                  reason='Native hydrostatic revision; correction trends restart with subsequent batches')
        elif a.evidence.get('source_changed'):
            self.history = []
            self.event('auto_history_reset', attempt=a.attempt, source_changed=True,
                  reason='Native source/control transition; correction trends restart with subsequent batches')
        else:
            self.history.append(a.evidence)
        write_json_report(self.journal/'result.json', self.result)
        self.event('auto_assessment', attempt=a.attempt, candidate=a.evidence['candidate'],
              counts=a.evidence['counts']['totals'], checkpoint=a.evidence['checkpoint'],
              solver_maximum_changes=[r.get('solver_maximum_change') for r in a.evidence['records']])
        if self.pending:
            return False
        self.remember(a.native)
        a.decision, a.trail = policies.choose(context('success'))
        a.entry['decision'] = a.decision.summary()
        a.entry['policy_evaluations'] = a.trail

    def apply_decision(self, a):
        """Act on the attempt's decision."""
        write_json_report(self.journal/'result.json', self.result)
        self.event('auto_decision', attempt=a.attempt, decision=a.decision.summary(), evaluations=a.trail)
        if a.decision.kind == 'converged':
            if self.base_phase != 'verify' or not a.evidence.get('fresh_verified'):
                raise RunnerError('Policy requested convergence without independent fresh-Jacobian evidence')
            with model_mutation_guard(self.model, RunnerError):
                self.check_inputs()
                original_rows = control_occurrences((self.originals/'VADAT').read_text())
                current_rows = control_occurrences((self.model/'VADAT').read_text())
                reuse = {}
                for key in ('N_FIX_BA', 'FIX_BA'):
                    before = original_rows.get(key, [])
                    current = current_rows.get(key, [])
                    if len(before) > 1 or len(current) > 1:
                        raise RunnerError(f'Ambiguous [{key}]; BA reuse restoration refused')
                    value = before[0]['value'] if before else None
                    if value != (current[0]['value'] if current else None):
                        reuse[key] = value
                if reuse:
                    record = _action(self.model, self.journal, self.result['actions'], 'restore_ba_reuse',
                        'Fresh-Jacobian verification passed; restored starting BA-reuse settings for future runs',
                        {'VADAT': reuse}, policy_id='verified_convergence')
                    # Only future solver controls changed. Keep the verified
                    # checkpoint and its matching recovery controls together.
                    copy_readable(self.model/'VADAT', self.recovery/'VADAT')
                    self.expected[self.model/'VADAT'] = _signature(self.model/'VADAT')
                    self.result['ba_reuse_restoration'] = record
                    self.event('auto_action', action=record)
            self.result.update(status='succeeded', numerical_convergence='verified with fresh Jacobians',
                          scientific_acceptance='requires separate quality review', quality=a.evidence['quality'],
                          final_checkpoint=a.evidence['checkpoint'])
            self.remember(a.native)
            return True
        if a.decision.kind == 'stop':
            self.result.update(status='needs_review', reason=a.decision.reason)
            return True
        if a.decision.kind == 'action':
            if a.decision.batch_iterations is not None:
                if self.options['max_iterations']-self.result['iterations_used'] < a.decision.batch_iterations:
                    self.result.update(status='limit_reached', reason='Insufficient budget for the contiguous recovery batch')
                    return True
            if a.decision.steps:
                if (sum(s.iterations for s in a.decision.steps) > self.options['max_iterations']-self.result['iterations_used'] or
                        len(a.decision.steps) > self.options['max_attempts']-a.attempt):
                    if a.decision.retain_failed_checkpoint:
                        with model_mutation_guard(self.model, RunnerError):
                            self.check_inputs()
                            self.restore()
                        a.entry['checkpoint_restored'] = True
                        a.entry['checkpoint_provisional_rolled_back'] = True
                    self.result.update(status='limit_reached', reason='Insufficient budget to complete the selected recovery and its verification')
                    return True
            if a.decision.steps:
                self.pending = a.decision
                self.step_index = 0
            self.action(a.decision)
            if a.decision.batch_iterations is not None:
                self.batch_iterations = a.decision.batch_iterations
                self.result['batch_iterations'] = self.batch_iterations
            self.history = []
            if not a.decision.steps:
                self.base_phase = a.decision.next_phase
        elif a.decision.kind != 'continue':
            raise RunnerError(f'Unknown automatic decision kind: {a.decision.kind}')
        return False

    def run_attempt(self, attempt):
        """Run one attempt through its phases; True ends the attempt loop."""
        a = _Attempt(attempt)
        if self.plan_attempt(a) or self.prepare_native(a):
            return True
        self.execute(a)
        signal = self.evaluate(a)
        if signal is None and a.failure is None:
            signal = self.after_success(a)
        if signal is not None:
            return signal
        return self.apply_decision(a)

    def finish(self):
        """Roll back an unfinished recovery and write the final result and issue report."""
        if self.pending:
            try:
                with model_mutation_guard(self.model, RunnerError):
                    self.check_inputs()
                    self.restore()
                self.result['provisional_recovery_rolled_back'] = self.pending.policy_id
                self.result['restored_checkpoint'] = (read_pointer(self.model/'POINT1')['iterations']
                                                 if (self.model/'POINT1').exists() else None)
                # Successful native attempts can still be discarded when
                # their surrounding multi-step recovery remains provisional.
                for entry in reversed(self.result['attempts']):
                    if entry['phase'] not in {s.name for s in self.pending.steps}:
                        break
                    entry['checkpoint_restored'] = True
                    entry['provisional_checkpoint_discarded'] = True
                if self.pending.reversible_trial:
                    self.finish_trial(self.pending, 'aborted', self.result.get('reason', self.result['status']))
                    if self.pending.policy_id == 'global_ng' and self.trial_resume_state is not None:
                        from . import trial_resume as auto_trial_resume
                        with model_mutation_guard(self.model, RunnerError):
                            self.check_inputs()
                            auto_trial_resume.restore_diagnostics(self.model, self.trial_resume_state)
                            if self.result['status'] not in {'cancelled', 'timeout', 'stopped'}:
                                self.retire_trial_resume()
                self.history = []
                self.remember(self.plan)
            except (OSError, ValueError) as exc:
                self.result['recovery_error'] = str(exc)
        self.result['finished_at'] = datetime.now(timezone.utc).isoformat()
        self.result['recovery_directory'] = str(self.recovery)
        if self.working_root.exists():
            try:
                shutil.rmtree(self.working_root)
            except OSError as exc:
                self.result['cleanup_warning'] = str(exc)
        if self.result['status'] in {'needs_review', 'runner_error', 'limit_reached', 'preflight_failed'}:
            try:
                _issue_report(self.journal, self.plan, self.result, self.native_result)
            except OSError as exc:
                self.result['issue_report_error'] = str(exc)
        write_json_report(self.journal/'result.json', self.result)


def run_auto_plan(plan, emit=None, *, stop_requested=None):
    if not plan['ready']:
        raise RunnerError('Automatic preflight failed: ' + '; '.join(plan['errors']))
    if plan['auto'].get('version') != 14:
        raise RunnerError('Automatic restart protocol changed since preview; prepare a new plan')
    if plan['auto'].get('policies') != policies.manifest():
        raise RunnerError('Automatic policies changed since preview; prepare a new plan')
    model = Path(plan['model'])
    options = plan['auto']
    with model_run_reservation(model, RunnerError):
        with model_mutation_guard(model, RunnerError):
            for old in [*plan['inputs'], plan['executable_snapshot']]:
                if snapshot(Path(old['path'])) != old:
                    raise RunnerError(f"Input changed since automatic preflight: {old['path']}")
            root = model/'.cmfgen-runs'
            if root.is_symlink():
                raise RunnerError('Refusing symlinked run archive')
            mkdir_readable(root, exist_ok=True)
            run_id = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-auto-' + uuid.uuid4().hex[:8]
            journal = root/run_id
            mkdir_readable(journal)
            write_json_report(journal/'plan.json', plan)
            originals = journal/'original-controls'
            mkdir_readable(originals)
            for name in (*NATIVE_CONTROLS, 'ADJUST_CORRECTIONS'):
                check_safe_file(model/name)
                if (model/name).exists():
                    copy_readable(model/name, originals/name)
            original_controls = {
                p.name: {key: rows[0]['value'] for key, rows in control_occurrences(p.read_text()).items()
                         if len(rows) == 1} for p in originals.iterdir()}
            paths = {Path(r['path']) for r in plan['inputs'] if Path(r['path']).name not in DYNAMIC_NAMES}
            paths.update(model/n for n in (*NATIVE_CONTROLS, 'ADJUST_CORRECTIONS'))
            expected = {path: _signature(path) for path in paths}
            owned_links = {}
            recovery = capture_recovery(model, journal)
        result = {'run_id': run_id, 'stage': 'main', 'kind': 'auto', 'status': 'running',
                  'journal': str(journal), 'started_at': datetime.now(timezone.utc).isoformat(),
                  'attempts': [], 'actions': [], 'iterations_used': 0,
                  'scientific_acceptance': 'not assessed'}
        run = _AutoRun(plan, emit, stop_requested, run_id=run_id, journal=journal, originals=originals,
                       original_controls=original_controls, expected=expected, owned_links=owned_links,
                       recovery=recovery, result=result)
        write_json_report(journal/'result.json', result)
        try:
            run.event('auto_started', policy=options)
            run.prepare()
            run.resume_trial()
            run.resume_history()
            for attempt in range(run.attempt_start, options['max_attempts']+1):
                if run.run_attempt(attempt):
                    break
            else:
                result.update(status='limit_reached', reason='Automatic attempt budget exhausted')
        except KeyboardInterrupt:
            result.update(status='cancelled', reason='Automatic run cancelled')
            try:
                with model_mutation_guard(model, RunnerError):
                    run.check_inputs()
                    run.restore()
            except (OSError, ValueError) as exc:
                result['reason'] += f'; recovery left for review: {exc}'
        except (OSError, ValueError) as exc:
            result.update(status='needs_review', reason=str(exc))
        except Exception as exc:
            result.update(status='runner_error', reason=f'{type(exc).__name__}: {exc}')
        finally:
            run.finish()
        run.event('auto_finished', status=result['status'], reason=result.get('reason'), journal=str(journal))
        return result
