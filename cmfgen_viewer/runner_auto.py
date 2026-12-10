"""Bounded, opt-in main-stage convergence controller.

All tested remedies are selected automatically through auto_policies. This
module owns guarded execution, provisional recovery steps and durable reports.
"""
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
import os
import shutil
import time
import uuid

from .auto_diagnostics import assess, number, control_value
from .auto_hydro import NATIVE_CONTROLS, capture_controls, enabled, native_updates, revisions
from . import auto_policies as policies
from .model.control_files import NATIVE_VADAT_KEY_SPELLINGS, control_occurrences
from .model.activity import model_mutation_guard, model_run_reservation
from .runner.native_diagnostics import latest_main_log
from .model.recovery_files import retire_recovery
from .model.control_patches import patch_control_text
from .core.errors import RunnerError
from .core.file_snapshot import snapshot
from .runner.recipe import build_run_plan
from .model.checkpoint_state import RESTART_FILES, read_pointer
from .core.workflow_permissions import copy_readable, mkdir_readable, open_readable

RECOVERY_NAMES = (*RESTART_FILES, *NATIVE_CONTROLS, 'ADJUST_CORRECTIONS', 'MODEL', 'RVTJ', 'MOD_SUM',
                  'OUTGEN', 'CORRECTION_SUM', 'CORRECTION_LINK')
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
    from .auto_native_cycle import allows_full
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


def _safe(path):
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise RunnerError(f'Unsafe automatic-mode file: {path}')


def _signature(path):
    info = snapshot(path)
    return (info['exists'], info.get('size'), info.get('sha256')) if info.get('sha256') else info


def capture_recovery(model, journal, previous=None):
    """Commit a new rolling recovery snapshot before removing its predecessor."""
    from .runner.run import write_json_report
    paths = [model/n for n in RECOVERY_NAMES]
    for path in paths:
        _safe(path)
    size = sum(p.stat().st_size for p in paths if p.exists())
    if shutil.disk_usage(model).free < size + 64*1024**2:
        raise RunnerError('Insufficient disk space for the full automatic recovery snapshot')
    target = journal / ('recovery-' + uuid.uuid4().hex[:8])
    mkdir_readable(target)
    present = []
    try:
        for path in paths:
            if path.exists():
                copy_readable(path, target/path.name)
                present.append(path.name)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    write_json_report(journal/'recovery.json', {'directory': target.name, 'present_files': present})
    if previous:
        try:
            shutil.rmtree(previous)
        except OSError as exc:
            # The new snapshot is already committed; do not report the old
            # (possibly partly removed) directory as the recovery checkpoint.
            try:
                with open_readable(journal/'recovery-cleanup.log', 'a') as stream:
                    stream.write(f'Could not remove superseded {previous}: {exc}\n')
            except OSError:
                pass  # recovery.json still identifies the committed snapshot.
    return target


def restore_recovery(model, recovery, *, report_directory=None):
    from .runner.run import publish_product, write_json_report
    report = (report_directory or recovery.parent) / ('restore-' + uuid.uuid4().hex[:8] + '.json')
    caches = [model/name for name in ('BAMAT', 'BAMATPNT', 'EDDFACTOR', 'EDDFACTOR_INFO')]
    record = {'snapshot': str(recovery), 'status': 'planned',
              'files': list(RECOVERY_NAMES), 'invalidated_caches': []}
    for path in caches:
        _safe(path)
        if path.exists():
            record['invalidated_caches'].append(snapshot(path))
    write_json_report(report, record)
    for name in RECOVERY_NAMES:
        destination = model/name
        _safe(destination)
        source = recovery/name
        if source.exists():
            publish_product(source, destination)
        else:
            destination.unlink(missing_ok=True)
    # A failed attempt may have replaced caches for a later population state.
    # Regenerate them rather than mixing them with the restored checkpoint.
    for path in caches:
        if path.exists():
            retire_recovery(path, recovery/('invalidated-' + path.name))
    record['status'] = 'restored'
    write_json_report(report, record)


def _action(model, journal, actions, kind, reason, changes=None, caches=(), *, policy_id='',
            evidence=None, preserve_caches=False, reversible_trial=False):
    """One journaled, reversible control action. Cache removals are whitelisted."""
    from .runner.run import write_json_report, write_control_file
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
        elif name not in {'VADAT', 'ADJUST_CORRECTIONS'}:
            raise RunnerError('Unsupported automatic control target')
        path = model/name
        _safe(path)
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
        if name not in {'BAMAT', 'BAMATPNT', 'EDDFACTOR', 'EDDFACTOR_INFO'}:
            raise RunnerError('Unsupported automatic cache retirement')
        path = model/name
        _safe(path)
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
        from .population_projection import apply_projection
        record['checkpoint_projection'] = apply_projection(model, (evidence or {})['projection'])
        write_json_report(folder/'action.json', record)
    if kind in {'bounded_ng', 'global_ng'}:
        from .auto_ng import mark_attempt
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
                from .core.workflow_permissions import make_readable
                destination = folder/(name + '.bak')
                path.rename(destination)
                make_readable(destination)
                record.setdefault('preserved_caches', {})[name] = str(destination)
            else:
                retire_recovery(path, folder/name)
    for name, data in rendered.items():
        path = model/name
        from .core.workflow_permissions import readable_mode
        write_control_file(path, data, readable_mode(path.stat().st_mode if path.exists() else 0o644))
    record['status'] = 'applied'
    write_json_report(folder/'action.json', record)
    return record


def _issue_report(journal, plan, result, native_result):
    """Leave a bounded, reproducible handoff for debugging the next missing rule."""
    from .runner.run import write_json_report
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


def run_auto_plan(plan, emit=None, *, stop_requested=None):
    from .runner.run import run_plan, write_json_report, read_tail
    if not plan['ready']:
        raise RunnerError('Automatic preflight failed: ' + '; '.join(plan['errors']))
    if plan['auto'].get('version') != 14:
        raise RunnerError('Automatic restart protocol changed since preview; prepare a new plan')
    if plan['auto'].get('policies') != policies.manifest():
        raise RunnerError('Automatic policies changed since preview; prepare a new plan')
    model = Path(plan['model'])
    options = plan['auto']
    batch_iterations = options['batch_iterations']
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
                _safe(model/name)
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

        def event(kind, **values):
            item = {'event': kind, 'run_id': run_id, 'time': datetime.now(timezone.utc).isoformat(),
                    'stage': 'main', **values}
            with open_readable(journal/'events.jsonl', 'a') as stream:
                import json
                stream.write(json.dumps(item, allow_nan=False)+'\n')
            if emit:
                emit(item)

        def check_inputs(*, native_setup=False):
            for path, target in owned_links.items():
                if not path.is_symlink() or os.readlink(path) != target:
                    raise RunnerError(f'Input link changed during automatic execution: {path}; preserving the edit')
            if snapshot(Path(plan['executable'])) != plan['executable_snapshot']:
                raise RunnerError('Executable changed during automatic execution; review before continuing')
            for path, signature in expected.items():
                if native_setup and path.name in DYNAMIC_NAMES:
                    continue  # Native temporary controls are restored before the outer check.
                if _signature(path) != signature:
                    raise RunnerError(f'Input changed during automatic execution: {path}; preserving the edit')

        def action(decision):
            nonlocal recovery, trial_resume_state
            with model_mutation_guard(model, RunnerError):
                check_inputs()
                if decision.action == 'global_ng' and decision.reversible_trial:
                    from . import auto_trial_resume
                    try:
                        trial_resume_state = auto_trial_resume.begin(model, plan, decision, recovery, journal)
                    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                        event('auto_trial_resume_unavailable', reason=str(exc))
                if decision.action in {'localized_population_projection', 'bounded_ng', 'global_ng'} and (
                        pending is not decision or not decision.steps):
                    raise RunnerError('Checkpoint mutation must be a provisional recovery procedure')
                record = _action(model, journal, result['actions'], decision.action, decision.reason,
                                 decision.changes, decision.caches, policy_id=decision.policy_id,
                                 evidence=decision.evidence, preserve_caches=decision.preserve_caches,
                                 reversible_trial=decision.reversible_trial)
                if not decision.steps and pending is None:
                    recovery = capture_recovery(model, journal, recovery)
                for path in expected:
                    expected[path] = _signature(path)
            write_json_report(journal/'result.json', result)
            event('auto_action', action=record)

        def restore(source=None):
            restore_recovery(model, source or recovery, report_directory=journal)
            for name in (*NATIVE_CONTROLS, 'ADJUST_CORRECTIONS'):
                expected[model/name] = _signature(model/name)

        def finish_trial(decision, outcome, reason=''):
            record = next((a for a in reversed(result['actions'])
                           if a.get('policy_id') == decision.policy_id and a.get('reversible_trial')), None)
            if record is None:
                return  # Even creating the action directory may have failed.
            record.update(trial_outcome=outcome, trial_reason=reason)
            write_json_report(Path(record['directory'])/'action.json', record)

        history = []
        prior_actions = []
        attempt_start = 1
        initializing = True
        base_phase = 'iterate'
        pending = None
        trial_resume_state = None
        step_index = 0
        verification_anchor = None
        verification_history = []
        native_result = None
        working = None
        working_root = journal/'provisional'
        deadline = time.monotonic()+plan['timeout'] if plan.get('timeout') is not None else None
        def remember(native, *, locked=False):
            from . import auto_history
            from contextlib import nullcontext
            try:
                with nullcontext() if locked else model_mutation_guard(model, RunnerError):
                    check_inputs()
                    if (history and native_result is not None and
                            not auto_history.inputs_unchanged(model, native, native_result['journal'],
                                ignore=('VADAT', 'IN_ITS'), require_complete=False)):
                        raise RunnerError('Run-start source inputs or dependencies changed; history not promoted')
                    auto_history.save(model, native, history, prior_actions+result['actions'], journal)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                event('auto_history_unavailable', reason=str(exc))

        def retire_trial_resume():
            from .auto_trial_resume import retire
            try:
                retire(model)
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                event('auto_trial_resume_unavailable', reason=str(exc))

        write_json_report(journal/'result.json', result)
        try:
            event('auto_started', policy=options)
            with model_mutation_guard(model, RunnerError):
                check_inputs()
                preparation, trail = policies.choose(policies.Context(
                    model, 'prepare', plan, {}, {}, {}, [], 'iterate', result['actions'], ''))
                result['preparation'] = {'decision': preparation.summary(), 'policy_evaluations': trail}
            event('auto_preparation', **result['preparation'])
            if preparation.kind == 'stop':
                raise RunnerError(preparation.reason)
            if preparation.kind == 'action':
                action(preparation)
            elif preparation.kind != 'continue':
                raise RunnerError('Unsupported automatic preparation decision')
            if not (stop_requested is not None and stop_requested()):
                from . import auto_trial_resume
                with model_mutation_guard(model, RunnerError):
                    check_inputs()
                    offer = auto_trial_resume.load(model, plan)
                    if offer['usable']:
                        from .auto_ng import trial_decision
                        value = offer['state']
                        pending = replace(trial_decision(value['baseline'], global_trial=True), policy_id='global_ng')
                        step_index = value['completed_pairs']
                        trial_resume_state = value
                        # Own rollback before restoring even the first byte.
                        record = {'kind': 'global_ng', 'policy_id': 'global_ng', 'reversible_trial': True,
                                  'directory': str(journal/f'action-{len(result["actions"])+1:03d}'), 'evidence': value['baseline'],
                                  'reason': 'Resume completed provisional verification pairs'}
                        result['actions'].append(record)
                        write_json_report(journal/'result.json', result)
                        try:
                            decision, applied, trial_resume_state = auto_trial_resume.activate(model, plan, value, journal,
                                action_directory=record['directory'])
                        except BaseException:
                            from .auto_history import digest
                            for path in expected:
                                if (path.name in RECOVERY_NAMES and
                                        digest(path) == value['candidate_hashes'].get(path.name)):
                                    expected[path] = _signature(path)
                            raise
                        record.update(applied)
                        for path in expected:
                            expected[path] = _signature(path)
                        initializing = False
                        result['resumed_trial'] = {'policy_id': 'global_ng', 'completed_pairs': step_index,
                                                  'remaining_full_solves': 6-2*step_index,
                                                  'source': value['owner']}
                        write_json_report(journal/'result.json', result)
                        event('auto_trial_resumed', **result['resumed_trial'])
                        event('auto_action', action=record)
                    elif (model/'.cmfgen-runs'/auto_trial_resume.NAME).exists():
                        event('auto_trial_resume_unavailable', reason=offer['reason'])
            if pending is None and not (stop_requested is not None and stop_requested()):
                from . import auto_history
                with model_mutation_guard(model, RunnerError):
                    check_inputs()
                    resumed = auto_history.load(model, plan, exclude=journal)
                result['restart_history'] = {k: v for k, v in resumed.items() if k not in {'history', 'actions'}}
                event('auto_restart_history', **result['restart_history'])
                if resumed['usable']:
                    history, prior_actions = resumed['history'], resumed['actions']
                    if history and resumed.get('refresh_required'):
                        refresh = build_run_plan(model, stage='main',
                            cmfgen_root=Path(options['cmfgen_root']), atomic_root=Path(options['atomic_root']),
                            iterations=1, threads=plan.get('threads'), memory_mib=plan.get('memory_mib'),
                            no_core_dumps=plan.get('no_core_dumps', False),
                            timeout=max(.001, deadline-time.monotonic()) if deadline else None)
                        refresh['restart_history_probe'] = True
                        attempt_start = 2  # Radiation-only work still spends one native attempt.
                        refreshed = run_plan(refresh, emit, diagnose_main=False, stop_requested=stop_requested)
                        result['restart_history']['refresh'] = refreshed
                        with model_mutation_guard(model, RunnerError):
                            check_inputs()
                            if (refreshed['status'] != 'succeeded' or
                                    refreshed.get('startup_observed', {}).get('mode') != 'continuation'):
                                restore()
                                history = []
                                result['restart_history'].update(usable=False, reason='Radiation refresh failed; use fresh ordinary evidence')
                                if refreshed['status'] in {'cancelled', 'timeout', 'stopped'}:
                                    result.update(status=refreshed['status'],
                                                  reason='Restart diagnostic refresh interrupted; accepted checkpoint restored')
                            else:
                                recovery = capture_recovery(model, journal, recovery)
                                remember(plan, locked=True)
                    if history and result['status'] == 'running':
                        diagnostic_only = resumed.get('diagnostic_only', False)
                        with model_mutation_guard(model, RunnerError):
                            check_inputs()
                            startup_ctx = policies.Context(model, 'success', plan, {}, {}, history[-1], history,
                                'iterate', result['actions'], read_tail(model/'OUTGEN', 32*1024**2), original_controls,
                                options['max_iterations'], options['max_attempts']-(attempt_start-1), prior_actions,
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
                        result['startup_diagnosis'] = {'decision': decision.summary(), 'policy_evaluations': trail}
                        if deferred:
                            result['startup_diagnosis']['deferred_reason'] = 'Collect fresh local-build evidence before applying a remedy'
                        event('auto_startup_diagnosis', **result['startup_diagnosis'])
                        if diagnostic_only:
                            history = []
                        if stop_requested is not None and stop_requested():
                            result.update(status='stopped', reason='Clean stop after restart diagnosis; no remedy applied')
                        elif decision.kind == 'stop':
                            result.update(status='needs_review', reason=decision.reason)
                        elif decision.kind == 'action' and not deferred:
                            if (sum(s.iterations for s in decision.steps) > options['max_iterations'] or
                                    len(decision.steps) > options['max_attempts']-(attempt_start-1)):
                                raise RunnerError('Insufficient restart budget for the selected remedy')
                            if decision.steps:
                                pending, step_index = decision, 0
                            action(decision)
                            if decision.batch_iterations is not None:
                                batch_iterations = decision.batch_iterations
                            history = []
                            if not decision.steps:
                                base_phase = decision.next_phase
                        elif not deferred and decision.kind != 'continue':
                            raise RunnerError('Historical evidence cannot certify convergence')
            for attempt in range(attempt_start, options['max_attempts']+1):
                if result['status'] != 'running':
                    break
                if stop_requested is not None and stop_requested():
                    result.update(status='stopped', reason='Clean stop requested; no further automatic attempts')
                    break
                step = pending.steps[step_index] if pending else None
                initializing_only = bool(step and step.initialization_only)
                phase = step.name if step else base_phase
                remaining = options['max_iterations']-result['iterations_used']
                minimum = sum(s.iterations for s in pending.steps[step_index:]) if pending else (2 if base_phase == 'verify' else 1)
                attempts_needed = len(pending.steps)-step_index if pending else 1
                if remaining < minimum or options['max_attempts']-attempt+1 < attempts_needed:
                    result.update(status='limit_reached', reason='Insufficient budget to complete the pending recovery or verification')
                    break
                if deadline is not None and time.monotonic() >= deadline:
                    result.update(status='timeout', reason='Shared automatic execution timeout reached')
                    break
                requested = step.iterations if step else (3 if base_phase == 'verify' else batch_iterations)
                batch = min(requested, remaining)
                with model_mutation_guard(model, RunnerError):
                    check_inputs()
                    step_options = step.native_options if step else {}
                    if set(step_options) - {'hydro_recovery_probe', 'hydro_seed_probe', 'lte_initialization', 't_exc', 'pop_initialization', 'population_recovery_probe', 'opacity_lte_seed', 'lte_structure_seed', 'global_ng_probe'}:
                        raise RunnerError('Recovery step requested unsupported native options')
                    kwargs = {key: plan.get(key) for key in ('threads', 'memory_mib', 'no_core_dumps')}
                    native = build_run_plan(model, stage='test' if initializing_only else 'main', cmfgen_root=Path(options['cmfgen_root']),
                        atomic_root=Path(options['atomic_root']), iterations=None if initializing_only else batch,
                        opacity_lte_seed=bool(step_options.get('opacity_lte_seed')),
                        lte_structure_seed=bool(step_options.get('lte_structure_seed')),
                        fresh_start=bool(initializing and plan.get('fresh_start')),
                        lte_initialization=bool(step_options.get('lte_initialization',
                            initializing and (plan.get('initialization') or {}).get('method') == 'LTE')),
                        pop_initialization=bool(step_options.get('pop_initialization',
                            initializing and (plan.get('initialization') or {}).get('method') == 'POP')),
                        t_exc=step_options.get('t_exc', (plan.get('initialization') or {}).get('t_exc', 1.0)),
                        timeout=max(0.001, deadline-time.monotonic()) if deadline is not None else None,
                        **kwargs)
                    if not native['ready']:
                        result.update(status='preflight_failed', reason='; '.join(native['errors']))
                        break
                    if 'hydro_recovery_probe' in step_options:
                        native['hydro_recovery_probe'] = step_options['hydro_recovery_probe']
                    if step_options.get('hydro_seed_probe'):
                        native['hydro_seed_probe'] = True
                    if step_options.get('population_recovery_probe'):
                        native['population_recovery_probe'] = True
                    if step_options.get('global_ng_probe'):
                        native['global_ng_probe'] = step_options['global_ng_probe']
                    from .main_recommendations import EVIDENCE_FILES
                    before = {name: snapshot(model/name) for name in EVIDENCE_FILES}
                    if pending and pending.policy_id == 'population_bootstrap':
                        from .runner.checkpoint_physics import checkpoint_physics
                        before['checkpoint_physics'] = checkpoint_physics(model)
                    elif pending and pending.policy_id == 'population_guard':
                        from .runner.checkpoint_physics import checkpoint_physics
                        before['checkpoint_physics'] = checkpoint_physics(model)
                    elif native['restart']['mode'] == 'continuation':
                        from .auto_recovery import repaired_runtime
                        if repaired_runtime(native):
                            from .runner.checkpoint_physics import checkpoint_physics
                            try:
                                before['checkpoint_physics'] = checkpoint_physics(model)
                            except (OSError, ValueError):
                                pass  # Unknown atomic/layout metadata cannot authorize guard recovery.
                    if step and step.repeat_on_native_fallback:
                        if 'checkpoint_physics' not in before:
                            raise RunnerError('Repeatable verification lacks a physical baseline')
                        if verification_anchor is None:
                            verification_anchor = before['checkpoint_physics']
                        before['checkpoint_physics'] = verification_anchor
                    controls_before = capture_controls(model)
                    solution_offset = (model/'STEQ_VALS').stat().st_size if (model/'STEQ_VALS').exists() else 0
                    if pending:
                        mkdir_readable(working_root, exist_ok=True)
                        working = capture_recovery(model, working_root, working)
                event('auto_attempt', attempt=attempt, phase=phase, requested_iterations=batch,
                      **({'initialization_only': True} if initializing_only else {}))
                write_json_report(journal/f'attempt-{attempt:03d}-plan.json', native)
                result['iterations_used'] += batch
                write_json_report(journal/'result.json', result)
                last_progress = None

                def forward(item):
                    nonlocal last_progress
                    if item['event'] == 'runner_links_ready':
                        # Adopt only the links this reviewed native plan has just
                        # installed, before any solver code or caller callback runs.
                        for link in native['links']:
                            path = model/link['name']
                            if path not in expected:
                                continue
                            if not path.is_symlink() or os.readlink(path) != link['target']:
                                raise RunnerError(f'Reviewed runner link was not installed: {path}')
                            owned_links[path] = link['target']
                            expected[path] = _signature(path)
                        check_inputs(native_setup=True)  # Only source-file edits are checked during temporary overrides.
                    if emit:
                        emit({**item, 'auto_attempt': attempt, 'auto_phase': phase})
                    if item['event'] == 'progress' and item.get('current') != last_progress:
                        last_progress = item.get('current')
                        event('auto_observation', attempt=attempt, progress=item)

                native_result = run_plan(native, forward, diagnose_main=False, stop_requested=stop_requested)
                entry = {'attempt': attempt, 'phase': phase, 'requested_iterations': batch,
                         'charged_iterations': batch, 'status': native_result['status'],
                         'journal': native_result['journal']}
                if initializing_only:
                    entry['initialization_only'] = True
                result['attempts'].append(entry)
                write_json_report(journal/'result.json', result)
                with model_mutation_guard(model, RunnerError):
                    text = latest_main_log(read_tail(model/'OUTGEN', 32*1024*1024))
                    observed = native_result.get('startup_observed', {})
                    process_text = '\n'.join(read_tail(Path(p['log']), 32*1024*1024)
                                             for p in native_result.get('passes', []) if p.get('log'))
                    iteration_overrides = dict(native['passes'][0]['overrides'])
                    if native.get('population_recovery_probe'):
                        iteration_overrides.update(DO_LAM_IT='T', DO_LAM_AUTO='F', DO_T_AUTO='F', DO_GT_AUTO='F')
                    if native.get('global_ng_probe'):
                        iteration_overrides.update(DO_LAM_IT='F', DO_LAM_AUTO='F', DO_T_AUTO='F', DO_GT_AUTO='F')
                    adopted = native_updates(model, text, controls_before, process_text=process_text,
                        iteration_overrides=iteration_overrides,
                        fresh_start=native['restart']['mode'] == 'fresh' and observed.get('mode') == 'fresh')
                    if adopted:
                        entry['native_control_updates'] = adopted
                        for name in adopted:
                            expected[model/name] = _signature(model/name)
                    check_inputs()
                    clean_stop = native_result['status'] in {'succeeded', 'stopped'} and (
                        native_result['status'] == 'stopped' or (stop_requested is not None and stop_requested()))
                    if clean_stop and pending:
                        entry['checkpoint_restored'] = True
                        result.update(status='stopped', reason='Clean stop during provisional recovery; conservative checkpoint restored')
                        break  # Finally rolls back the entire unfinished recipe.
                    failure = native_result if native_result['status'] not in (
                        {'succeeded', 'stopped', 'tested'} if initializing_only else {'succeeded', 'stopped'}) else None
                    evidence = {}
                    verification_waiting = False

                    def context(when, outcome=native_result):
                        return policies.Context(model, when, native, outcome, before, evidence,
                            history, phase if pending else base_phase, result['actions'], text,
                            original_controls, options['max_iterations']-result['iterations_used'],
                            options['max_attempts']-attempt, prior_actions)

                    if failure is None:
                        try:
                            observed = native_result['passes'][-1].get('startup_observed', {})
                            if native['restart']['mode'] == 'continuation' and observed.get('mode') != 'continuation':
                                raise RunnerError('Native continuation was not confirmed')
                            if initializing_only:
                                from .auto_diagnostics import assess_initialization
                                evidence = assess_initialization(model, native_result, before)
                            else:
                                from .auto_native_events import checkpoint_updates
                                transitions = (adopted.get('VADAT') or {}).get('native_transitions', [])
                                updates = checkpoint_updates(model, text,
                                    grids=(adopted.get('ADJUST_R_DEFAULTS') or {}).get('grid_revisions', []),
                                    grey_release=('fixed_j_release' in transitions and
                                        control_value(model, 'IN_ITS', 'DO_GT_AUTO', 'T').upper().strip('.') in {'T', 'TRUE'}))
                                evidence = assess(model, native_result, before, solution_offset, batch,
                                                  hydro_revisions=revisions(text), checkpoint_events=updates)
                            if ((adopted.get('VADAT') or {}).get('xray_normalization') or
                                    (adopted.get('VADAT') or {}).get('native_transitions')):
                                evidence.update(candidate=False, fresh_verified=False, population_cycle=None, source_changed=True)
                                history = []  # Raw requests across different X-ray sources are not a trend.
                            # Charge measured work once, even if a later remedy
                            # validator rejects this provisional checkpoint.
                            result['iterations_used'] += evidence['iterations']-batch
                            entry['charged_iterations'] = evidence['iterations']
                            if evidence['iterations'] > batch:
                                entry['native_iteration_extension'] = {
                                    'reason': 'Native iteration schedule extended the requested batch',
                                    'requested': batch, 'actual': evidence['iterations']}
                                event('auto_native_extension', attempt=attempt, **entry['native_iteration_extension'])
                                if result['iterations_used'] > options['max_iterations']:
                                    entry.update(evidence=evidence, checkpoint_restored=True)
                                    restore()
                                    result.update(status='limit_reached',
                                                  reason='Native execution exceeded the shared automatic iteration budget')
                                    break
                            if step:
                                entry.update(step.validate(context('success')) or {})
                        except policies.VerificationPending as exc:
                            if not step or not step.repeat_on_native_fallback:
                                raise RunnerError('Unexpected deferred recovery verification') from exc
                            verification_waiting = True
                            entry.update(exc.checks)
                            entry.update(verification_pending=True, verification_reason=str(exc))
                        except policies.TrialRejected as exc:
                            if not pending or not pending.reversible_trial:
                                raise
                            restore()
                            finish_trial(pending, 'rejected', str(exc))
                            if pending.policy_id == 'global_ng':
                                if trial_resume_state is not None:
                                    from .auto_trial_resume import restore_diagnostics
                                    restore_diagnostics(model, trial_resume_state)
                                retire_trial_resume()
                            entry.update(evidence=evidence, optimization_rejected=str(exc), checkpoint_restored=True,
                                decision=policies.Decision('continue', 'Performance trial rejected; conservative checkpoint restored',
                                                          policy_id=pending.policy_id).summary())
                            pending = None
                            base_phase = 'iterate'
                            history = []
                            remember(native, locked=True)
                            write_json_report(journal/'result.json', result)
                            event('auto_performance_trial', outcome='rejected', attempt=attempt, reason=str(exc))
                            continue
                        except (OSError, ValueError) as exc:
                            failure = {**native_result, 'status': 'invalid_evidence', 'error': str(exc)}
                            entry['validation_error'] = str(exc)
                    if failure is not None:
                        if native_result['status'] in {'cancelled', 'timeout'}:
                            restore()
                            entry['checkpoint_restored'] = True
                            result.update(status=native_result['status'], reason='Native attempt interrupted; stable restart restored')
                            break
                        if stop_requested is not None and stop_requested():
                            restore()
                            entry['checkpoint_restored'] = True
                            result.update(status='needs_review', reason='Clean stop could not validate native output; stable restart restored')
                            break
                        decision, trail = policies.choose(context('failure', failure))
                        if pending and decision.steps:
                            decision = policies.Decision('stop', 'Nested multi-step recovery is unsupported; '
                                f'{pending.policy_id} failed at {step.name}', policy_id=decision.policy_id)
                        entry['decision'] = decision.summary()
                        entry['policy_evaluations'] = trail
                        if decision.retain_failed_checkpoint and decision.kind == 'action' and not pending:
                            entry['checkpoint_provisional'] = True
                        elif pending and decision.kind == 'action':
                            # A known simple fix (e.g. stale radiation cache)
                            # retries this step, without repeating the guard-off
                            # bridge or committing the provisional atmosphere.
                            restore(working)
                            entry['restored_state'] = 'recovery_step'
                        else:
                            restore()
                        entry['checkpoint_restored'] = not entry.get('checkpoint_provisional', False)
                    else:
                        entry['evidence'] = evidence
                        if pending and pending.policy_id == 'global_ng' and trial_resume_state is not None and step_index < 2:
                            from . import auto_trial_resume
                            try:
                                trial_resume_state = auto_trial_resume.save_pair(model, plan, trial_resume_state,
                                    step_index+1, evidence, journal, result['actions'][-1])
                                event('auto_trial_pair_saved', completed_pairs=step_index+1,
                                      checkpoint=evidence['checkpoint'])
                            except (OSError, ValueError) as exc:
                                event('auto_trial_resume_unavailable', reason=str(exc))
                        # A multi-step remedy remains provisional until ALL
                        # validators pass. One baseline covers the entire recipe.
                        if not pending or (step_index == len(pending.steps)-1 and not verification_waiting):
                            recovery = capture_recovery(model, journal, recovery)
                        initializing = False
                if failure is None:
                    if clean_stop:
                        if not any(evidence.get(k) for k in ('hydro_revisions', 'ng_accelerations', 'checkpoint_updates', 'source_changed')):
                            history.append(evidence)
                        else:
                            history = []
                        remember(native)
                        result.update(status='stopped', reason='Clean stop requested; completed checkpoint retained',
                                      final_checkpoint=evidence['checkpoint'])
                        break
                    if verification_waiting:
                        if evidence['hydro_revisions'] or evidence.get('checkpoint_updates') or evidence.get('source_changed') or evidence.get('ng_accelerations'):
                            verification_history = []
                        else:
                            verification_history.append(evidence)
                        diagnosis = policies.pending_verification_check(
                            replace(context('success'), history=verification_history))
                        if diagnosis:
                            entry['decision'] = diagnosis.summary()
                            result.update(status='needs_review', reason=diagnosis.reason)
                            event('auto_decision', attempt=attempt, decision=diagnosis.summary(), evaluations=[])
                            break
                        write_json_report(journal/'result.json', result)
                        event('auto_verification_pending', attempt=attempt, phase=phase,
                              checkpoint=evidence['checkpoint'], reason=entry['verification_reason'])
                        continue
                    completed_global_trial = False
                    if pending:
                        verification_anchor = None
                        verification_history = []
                        step_index += 1
                        if step_index == len(pending.steps):
                            completed_global_trial = pending.policy_id == 'global_ng'
                            entry['recovery_verified'] = pending.policy_id
                            if pending.reversible_trial:
                                finish_trial(pending, 'accepted')
                                if pending.policy_id == 'global_ng':
                                    retire_trial_resume()
                                event('auto_performance_trial', outcome='accepted', attempt=attempt,
                                      reason='Guarded performance adjustment passed')
                            pending = None
                            base_phase = 'iterate'
                            history = []  # Do not mix correction trends across a recovery.
                    if initializing_only:
                        history = []  # An initialized checkpoint is not a solved batch.
                        write_json_report(journal/'result.json', result)
                        event('auto_initialized', attempt=attempt, phase=phase,
                              checkpoint=evidence['checkpoint'],
                              reason='Initialized a positive, charge-conserving checkpoint; no radiation iterations performed')
                        continue
                    if completed_global_trial:
                        history = []  # Global trial solves are not post-trial ordinary observations.
                    elif evidence.get('checkpoint_updates') or evidence.get('ng_accelerations'):
                        history = []
                        event('auto_history_reset', attempt=attempt, checkpoint_updates=evidence.get('checkpoint_updates', []),
                              reason='Native checkpoint update; correction trends restart with subsequent batches')
                    elif evidence['hydro_revisions']:
                        history = []  # Mixed pre/post-hydro vectors are not a trend baseline.
                        event('auto_history_reset', attempt=attempt, hydro_revisions=evidence['hydro_revisions'],
                              reason='Native hydrostatic revision; correction trends restart with subsequent batches')
                    elif evidence.get('source_changed'):
                        history = []
                        event('auto_history_reset', attempt=attempt, source_changed=True,
                              reason='Native source/control transition; correction trends restart with subsequent batches')
                    else:
                        history.append(evidence)
                    write_json_report(journal/'result.json', result)
                    event('auto_assessment', attempt=attempt, candidate=evidence['candidate'],
                          counts=evidence['counts']['totals'], checkpoint=evidence['checkpoint'],
                          solver_maximum_changes=[r.get('solver_maximum_change') for r in evidence['records']])
                    if pending:
                        continue
                    remember(native)
                    decision, trail = policies.choose(context('success'))
                    entry['decision'] = decision.summary()
                    entry['policy_evaluations'] = trail
                write_json_report(journal/'result.json', result)
                event('auto_decision', attempt=attempt, decision=decision.summary(), evaluations=trail)
                if decision.kind == 'converged':
                    if base_phase != 'verify' or not evidence.get('fresh_verified'):
                        raise RunnerError('Policy requested convergence without independent fresh-Jacobian evidence')
                    with model_mutation_guard(model, RunnerError):
                        check_inputs()
                        original_rows = control_occurrences((originals/'VADAT').read_text())
                        current_rows = control_occurrences((model/'VADAT').read_text())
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
                            record = _action(model, journal, result['actions'], 'restore_ba_reuse',
                                'Fresh-Jacobian verification passed; restored starting BA-reuse settings for future runs',
                                {'VADAT': reuse}, policy_id='verified_convergence')
                            # Only future solver controls changed. Keep the verified
                            # checkpoint and its matching recovery controls together.
                            copy_readable(model/'VADAT', recovery/'VADAT')
                            expected[model/'VADAT'] = _signature(model/'VADAT')
                            result['ba_reuse_restoration'] = record
                            event('auto_action', action=record)
                    result.update(status='succeeded', numerical_convergence='verified with fresh Jacobians',
                                  scientific_acceptance='requires separate quality review', quality=evidence['quality'],
                                  final_checkpoint=evidence['checkpoint'])
                    remember(native)
                    break
                if decision.kind == 'stop':
                    result.update(status='needs_review', reason=decision.reason)
                    break
                if decision.kind == 'action':
                    if decision.batch_iterations is not None:
                        if options['max_iterations']-result['iterations_used'] < decision.batch_iterations:
                            result.update(status='limit_reached', reason='Insufficient budget for the contiguous recovery batch')
                            break
                    if decision.steps:
                        if (sum(s.iterations for s in decision.steps) > options['max_iterations']-result['iterations_used'] or
                                len(decision.steps) > options['max_attempts']-attempt):
                            if decision.retain_failed_checkpoint:
                                with model_mutation_guard(model, RunnerError):
                                    check_inputs()
                                    restore()
                                entry['checkpoint_restored'] = True
                                entry['checkpoint_provisional_rolled_back'] = True
                            result.update(status='limit_reached', reason='Insufficient budget to complete the selected recovery and its verification')
                            break
                    if decision.steps:
                        pending = decision
                        step_index = 0
                    action(decision)
                    if decision.batch_iterations is not None:
                        batch_iterations = decision.batch_iterations
                        result['batch_iterations'] = batch_iterations
                    history = []
                    if not decision.steps:
                        base_phase = decision.next_phase
                elif decision.kind != 'continue':
                    raise RunnerError(f'Unknown automatic decision kind: {decision.kind}')
            else:
                result.update(status='limit_reached', reason='Automatic attempt budget exhausted')
        except KeyboardInterrupt:
            result.update(status='cancelled', reason='Automatic run cancelled')
            try:
                with model_mutation_guard(model, RunnerError):
                    check_inputs()
                    restore()
            except (OSError, ValueError) as exc:
                result['reason'] += f'; recovery left for review: {exc}'
        except (OSError, ValueError) as exc:
            result.update(status='needs_review', reason=str(exc))
        except Exception as exc:
            result.update(status='runner_error', reason=f'{type(exc).__name__}: {exc}')
        finally:
            if pending:
                try:
                    with model_mutation_guard(model, RunnerError):
                        check_inputs()
                        restore()
                    result['provisional_recovery_rolled_back'] = pending.policy_id
                    result['restored_checkpoint'] = (read_pointer(model/'POINT1')['iterations']
                                                     if (model/'POINT1').exists() else None)
                    # Successful native attempts can still be discarded when
                    # their surrounding multi-step recovery remains provisional.
                    for entry in reversed(result['attempts']):
                        if entry['phase'] not in {s.name for s in pending.steps}:
                            break
                        entry['checkpoint_restored'] = True
                        entry['provisional_checkpoint_discarded'] = True
                    if pending.reversible_trial:
                        finish_trial(pending, 'aborted', result.get('reason', result['status']))
                        if pending.policy_id == 'global_ng' and trial_resume_state is not None:
                            from . import auto_trial_resume
                            with model_mutation_guard(model, RunnerError):
                                check_inputs()
                                auto_trial_resume.restore_diagnostics(model, trial_resume_state)
                                if result['status'] not in {'cancelled', 'timeout', 'stopped'}:
                                    retire_trial_resume()
                    history = []
                    remember(plan)
                except (OSError, ValueError) as exc:
                    result['recovery_error'] = str(exc)
            result['finished_at'] = datetime.now(timezone.utc).isoformat()
            result['recovery_directory'] = str(recovery)
            if working_root.exists():
                try:
                    shutil.rmtree(working_root)
                except OSError as exc:
                    result['cleanup_warning'] = str(exc)
            if result['status'] in {'needs_review', 'runner_error', 'limit_reached', 'preflight_failed'}:
                try:
                    _issue_report(journal, plan, result, native_result)
                except OSError as exc:
                    result['issue_report_error'] = str(exc)
            write_json_report(journal/'result.json', result)
        event('auto_finished', status=result['status'], reason=result.get('reason'), journal=str(journal))
        return result
