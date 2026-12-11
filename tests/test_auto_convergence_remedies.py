"""Measured population-cycle diagnostics and provisional native recovery recipes."""
from pathlib import Path

import pytest

from test_runner_auto import auto_workspace
from test_auto_recovery import population_workspace, authenticate, unidentify
from test_auto_performance import performance_workspace
from cmfgen_viewer.runner.auto import history as auto_history
from cmfgen_viewer.runner.auto.diagnostics import assess, population_cycle, control_value, recent_population_cycle
from cmfgen_viewer.runner.run import run_plan
from cmfgen_viewer.core.file_snapshot import snapshot
from cmfgen_viewer.runner.recipe import build_run_plan

pytestmark = [pytest.mark.slow, pytest.mark.stub_process_scan]


def write_solutions(path, values, *, nt=4, nd=2):
    with path.open('w') as f:
        for value in values:
            f.write(' STEQ SOLUTION ARRAY\n\n')
            for i in range(1, nt+1):
                f.write(f'{i}( 1)# '+ ' '.join([str(-value/100 if i == 1 else 1.e-8)]*nd)+'\n')


def test_population_cycle_uses_raw_requests_and_preserves_small_coordinates(tmp_path):
    path=tmp_path/'STEQ_VALS'
    write_solutions(path,[.04,-.04,.04])
    e=population_cycle(path,0,4,2,.02)
    assert e['coordinates']==2 and e['complete_solution_arrays']==3
    assert e['depth_start']==1 and e['depth_end']==2
    assert e['raw_maxima_percent']==[.04]*3
    assert population_cycle(path,path.stat().st_size,4,2,.02) is None


@pytest.mark.parametrize('values', [[.04,.04,.04], [.04,-.02,.01], [.01,-.01,.01], [4,-4,4], [.04,-.04]])
def test_declining_or_unestablished_cycles_do_not_authorize_damping(tmp_path,values):
    path=tmp_path/'STEQ_VALS';write_solutions(path,values)
    assert population_cycle(path,0,4,2,.02) is None


@pytest.mark.parametrize('tail', [' STEQ SOLUTION ARRAY\n1( 1)# .0004 .0004\n',
                                 ' STEQ SOLUTION ARRAY\n1( 1)# NaN .0004\n'])
def test_incomplete_or_nonfinite_final_solution_is_not_cycle_evidence(tmp_path,tail):
    path=tmp_path/'STEQ_VALS';write_solutions(path,[.04,-.04,.04])
    path.write_text(path.read_text()+tail)
    assert population_cycle(path,0,4,2,.02) is None


@pytest.fixture
def convergence_workspace(performance_workspace):
    model,plan=performance_workspace
    exe=model.parent/'cmf/exe/cmfgen_dev.exe';code=exe.read_text()
    code=code.replace("out='Model started on: now\\n'", """if mode.startswith('tail_'):
 settled=relaxed if 'relax' in mode else float(get('VADAT','VFRAC_FG','20000'))<=.1 and float(get('VADAT','VFRAC_MOM','20000'))<=.1
 value=(.05 if mode.endswith('_bad') else .005) if settled else .04
if mode.startswith('thermal_'):
 settled = relaxed if 'damping' in mode else get('VADAT','INCL_dSLdT','F') == 'T'
 large = not settled or mode.endswith('_bad')
 value = 10 if large else .005
if mode == 'population_history' and not lam and not (p/'bootstrap-seen').exists(): value=5e7
out='Model started on: now\\n'""")
    anchor="  sol.write(f' 4( 1)# {t} 0.000001\\n')"
    assert anchor in code
    code=code.replace(anchor,"""  if mode.startswith('thermal_'):
   t=0.1*(-1 if it%2 else 1) if large else 0.00001
  if mode.startswith('tail_'):
   raw=value/100*(-1 if 'relax' in mode and it%2 else 1)
   sol.write(f' 1( 1)# {raw} {raw}\\n 2( 1)# .000001 .000001\\n 3( 1)# .000001 .000001\\n')
"""+anchor)
    code+='''
if mode.startswith(('tail_', 'thermal_')):
 (p/'OBSFLUX').write_text('Normalized luminosity check (normalized by L[ND])\\n1 1\\n')
 (p/'MEANOPAC').write_text('Depth Tau(Ross)\\n'+''.join('a '+str(i)+' '+str(50*i)+' '+' '.join(['1']*12)+'\\n' for i in [1,2]))
'''
    exe.write_text(code)
    (model/'VADAT').write_text((model/'VADAT').read_text().replace('T [STORE_BA]','F [STORE_BA]')+
                             'F [DO_HYDRO]\n20000 [VFRAC_FG]\n20000 [VFRAC_MOM]\n')
    authenticate(model)
    return model,plan


def record_restart_history(model, scenario, batch_sizes, *, copied):
    raw_log = model/'STEQ_VALS'
    exe = model.parent/'cmf/exe/cmfgen_dev.exe'
    exe.write_text(exe.read_text().replace('CMFGEN_VIEWER_PATCH 2026-10-31.1',
                                           r'CMFGEN_VIEWER_PATCH 2026-10-31.1\nCMFGEN_UPSTREAM 18-Jun-2025'))
    (model/'scenario').write_text(scenario)
    history = []
    for iterations in batch_sizes:
        native = build_run_plan(model, stage='main', cmfgen_root=model.parent/'cmf',
                                atomic_root=model.parent/'atomic', iterations=iterations)
        before = {name: snapshot(model/name) for name in ('OUTGEN', 'CORRECTION_SUM', 'RVTJ')}
        offset = raw_log.stat().st_size
        source = run_plan(native, diagnose_main=False)
        assert source['status'] == 'succeeded'
        history.append(assess(model, source, before, offset, iterations))
        assert history[-1]['iterations'] == iterations and not history[-1]['population_cycle']
    with (model/'OUTGEN').open('a') as log:
        log.write('CMFGEN viewer patch revision: 2026-10-31.1\nCMFGEN upstream release: 18-Jun-2025\n')
    auto_history.save(model, native, history, [], Path(source['journal']))
    if copied:
        with exe.open('a') as stream:
            stream.write('\n# Different build of the same native release\n')
    return history


@pytest.mark.parametrize('restart', ['same_build', 'copied_build', 'changed_raw_log'])
def test_restart_damps_population_cycle_across_short_accepted_batches(convergence_workspace, restart):
    model, plan = convergence_workspace
    raw_log = model/'STEQ_VALS'
    batch_sizes = (1, 1, 1) if restart == 'same_build' else (1, 2)
    history = record_restart_history(model, 'tail_relax', batch_sizes, copied=restart != 'same_build')
    if restart == 'changed_raw_log':
        original = raw_log.read_bytes()
        raw_log.write_bytes(original.replace(b' STEQ SOLUTION ARRAY', b'\tSTEQ SOLUTION ARRAY', 1))
        assert raw_log.read_bytes() != original

    result = run_plan(plan('tail_relax', max_attempts=3))

    assert result['restart_history']['usable']
    assert result['restart_history'].get('diagnostic_only', False) == (restart != 'same_build')
    diagnosis = result['startup_diagnosis']
    if restart == 'changed_raw_log':
        assert diagnosis['decision']['policy_id'] != 'population_relaxation'
        assert result['attempts'][0]['phase'] == 'iterate'
    else:
        assert 'deferred_reason' not in diagnosis
        decision = diagnosis['decision']
        assert decision['policy_id'] == 'population_relaxation'
        cycle = decision['evidence']['population_cycle']
        assert cycle['accepted_batches'] == len(batch_sizes)
        assert cycle['iterations'] == [r['global_iteration'] for batch in history for r in batch['records']]
        assert result['attempts'][0]['phase'] == 'population_relaxation_check'
        assert result['attempts'][0]['recovery_verified'] == 'population_relaxation'
        assert result['attempts'][-1]['phase'] == 'verify'
        assert result['status'] == 'succeeded'


@pytest.mark.parametrize('scenario,policy,phase,batch_sizes,measurement', [
    ('thermal_damping', 'local_relaxation', 'relaxation_check', (1, 2), 'temperature_iterations'),
    ('thermal_coupling', 'superlevel_temperature', 'superlevel_temperature_check', (1, 2), 'temperature_iterations'),
    ('population_history', 'population_bootstrap', 'population_lambda', (1, 1), 'increase_iterations'),
    ('tail_grid', 'stalled_transfer_refinement', 'transfer_refinement_check', (1,) * 9, 'stall_iterations'),
])
def test_copied_build_starts_other_provisional_remedies_from_history(
        convergence_workspace, scenario, policy, phase, batch_sizes, measurement):
    model, plan = convergence_workspace
    if scenario == 'thermal_coupling':
        vadat = model/'VADAT'
        vadat.write_text(vadat.read_text().replace('T [INCL_dSLdT]', 'F [INCL_dSLdT]'))
    history = record_restart_history(model, scenario, batch_sizes, copied=True)

    result = run_plan(plan(scenario, max_attempts=4))

    assert result['status'] == 'succeeded', result
    assert result['restart_history']['diagnostic_only']
    diagnosis = result['startup_diagnosis']
    assert 'deferred_reason' not in diagnosis
    assert diagnosis['decision']['policy_id'] == policy
    assert diagnosis['decision']['evidence'][measurement] == [
        row['global_iteration'] for batch in history for row in batch['records']]
    assert result['attempts'][0]['phase'] == phase
    assert any(a.get('recovery_verified') == policy for a in result['attempts'])
    assert result['attempts'][-1]['phase'] == 'verify'


def test_imported_temperature_trial_rolls_back_if_raw_requests_do_not_improve(convergence_workspace):
    model, plan = convergence_workspace
    record_restart_history(model, 'thermal_damping_bad', (2, 1), copied=True)
    checkpoint = (model/'POINT1').read_bytes()
    vadat = (model/'VADAT').read_bytes()

    result = run_plan(plan('thermal_damping_bad', max_attempts=3))

    assert result['attempts'][0]['phase'] == 'relaxation_check'
    assert 'did not reduce' in result['attempts'][0]['validation_error']
    assert result['provisional_recovery_rolled_back'] == 'local_relaxation'
    assert (model/'POINT1').read_bytes() == checkpoint
    assert (model/'VADAT').read_bytes() == vadat
    assert not (model/'ADJUST_CORRECTIONS').exists()


def test_changed_raw_log_cannot_trigger_thermal_remedy_at_restart(convergence_workspace):
    model, plan = convergence_workspace
    record_restart_history(model, 'thermal_damping', (2, 1), copied=True)
    log = model/'STEQ_VALS'
    original = log.read_bytes()
    changed = original.replace(b' STEQ SOLUTION ARRAY', b'\tSTEQ SOLUTION ARRAY', 1)
    assert changed != original and len(changed) == len(original)
    log.write_bytes(changed)

    result = run_plan(plan('thermal_damping', max_attempts=3))

    assert result['restart_history']['diagnostic_only']
    assert result['startup_diagnosis']['decision']['policy_id'] == 'continue'
    assert result['attempts'][0]['phase'] == 'iterate'


@pytest.mark.parametrize('boundary', ['gap', 'source', 'fallback', 'reused_matrix'])
def test_population_bootstrap_cannot_join_incompatible_increases(tmp_path, boundary):
    from cmfgen_viewer.runner.auto.decisions import Context
    from cmfgen_viewer.runner.auto.recovery import population_bootstrap

    def evidence(iteration):
        return {'checkpoint': iteration, 'counts': {'nd': 3, 'nt': 4},
                'records': [{'global_iteration': iteration, 'ba_computed': True,
                             'maximum_increase_percent': 5e7}]}

    previous = evidence(3 if boundary == 'gap' else 4)
    latest = evidence(5)
    if boundary == 'source':
        previous['source_changed'] = True
    if boundary == 'fallback':
        previous['records'][0].update(lambda_iteration=True, temperature_fixed=True)
    if boundary == 'reused_matrix':
        previous['records'][0]['ba_computed'] = False
    ctx = Context(tmp_path, 'success', {'restart': {'mode': 'continuation'}},
                  {}, {}, latest, [previous, latest], 'iterate', [], '')

    assert population_bootstrap(ctx) is None


def test_population_damping_joins_batches_during_automatic_run(convergence_workspace):
    _, plan = convergence_workspace
    result = run_plan(plan('tail_relax', iterations=2))

    assert result['status'] == 'succeeded'
    assert [a['phase'] for a in result['attempts']] == [
        'iterate', 'iterate', 'population_relaxation_check', 'verify']
    trial = next(a for a in result['actions'] if a['policy_id'] == 'population_relaxation')
    assert trial['evidence']['population_cycle']['accepted_batches'] == 2


@pytest.mark.parametrize('invalid', ['counter_gap', 'raw_gap', 'missing_array', 'fallback', 'reused_matrix'])
def test_restart_population_cycle_requires_contiguous_fresh_arrays(tmp_path, invalid):
    path = tmp_path/'STEQ_VALS'
    write_solutions(path, [.04])
    split = path.stat().st_size
    more = tmp_path/'latest'
    write_solutions(more, [-.04, .04] if invalid != 'missing_array' else [.04])
    gap = b'\n' if invalid == 'raw_gap' else b''
    with path.open('ab') as stream:
        stream.write(gap + more.read_bytes())
    counts = {'nt': 4, 'nd': 2}
    previous = {'counts': counts, 'solution_start_offset': 0, 'solution_end_offset': split,
                'records': [{'global_iteration': 5 if invalid != 'counter_gap' else 4,
                             'ba_computed': True}]}
    latest = {'counts': counts, 'checkpoint': 7, 'epsilon_percent': .02,
              'solution_start_offset': split + len(gap), 'solution_end_offset': path.stat().st_size,
              'records': [{'global_iteration': 6, 'ba_computed': invalid != 'reused_matrix',
                           'lambda_iteration': invalid == 'fallback'},
                          {'global_iteration': 7, 'ba_computed': True}]}
    assert recent_population_cycle(tmp_path, latest, [previous, latest])[0] is None


@pytest.mark.parametrize('mode,policy,phase', [('tail_relax','population_relaxation','population_relaxation_check'),
                                              ('tail_grid','stalled_transfer_refinement','transfer_refinement_check')])
def test_remedy_requires_native_followup_and_independent_verification(convergence_workspace,mode,policy,phase):
    model,plan=convergence_workspace
    result=run_plan(plan(mode))
    assert result['status']=='succeeded',result
    assert result['attempts'][-1]['phase']=='verify'
    assert result['attempts'][-1]['evidence']['fresh_verified']
    trial=next(a for a in result['actions'] if a['policy_id']==policy)
    assert trial['changes']['VADAT']['N_FIX_BA']=='0'
    attempt=next(a for a in result['attempts'] if a['phase']==phase)
    assert attempt['convergence_remedy_check']['raw_maximum_percent']==.005
    assert attempt['recovery_verified']==policy
    assert control_value(model,'VADAT','EPS_TERM')=='0.02'
    if mode=='tail_relax':
        assert control_value(model,'ADJUST_CORRECTIONS','RELAX')=='0.5'
    else:
        assert control_value(model,'VADAT','VFRAC_FG')==control_value(model,'VADAT','VFRAC_MOM')=='0.1'


@pytest.mark.parametrize('mode,policy', [('tail_relax_bad','population_relaxation'),
                                       ('tail_grid_bad','stalled_transfer_refinement')])
def test_unproductive_adjustment_restores_accepted_checkpoint_and_inputs(convergence_workspace,mode,policy):
    model,plan=convergence_workspace
    vadat=(model/'VADAT').read_bytes();saved={}
    def observe(event):
        if event['event']=='auto_action' and event['action']['policy_id']==policy:
            saved['pointer']=(model/'POINT1').read_bytes()
    result=run_plan(plan(mode),observe)
    assert result['status']=='needs_review',result
    assert result['provisional_recovery_rolled_back']==policy
    assert (model/'POINT1').read_bytes()==saved['pointer']
    assert (model/'VADAT').read_bytes()==vadat
    assert not (model/'ADJUST_CORRECTIONS').exists()


def test_unknown_runtime_never_authorizes_population_damping(convergence_workspace):
    model,plan=convergence_workspace
    unidentify(model)
    result=run_plan(plan('tail_relax',max_attempts=4))
    assert not any(a['policy_id']=='population_relaxation' for a in result['actions'])
    assert not (model/'ADJUST_CORRECTIONS').exists()


def test_population_damping_preserves_callers_scoped_controls(convergence_workspace):
    model,plan=convergence_workspace
    text='1 [L_ST]\n1 [L_END]\n1 [RELAX]\n0.1 [T_LIM]\n'
    (model/'ADJUST_CORRECTIONS').write_text(text)
    result=run_plan(plan('tail_relax',max_attempts=2))
    assert not any(a['policy_id']=='population_relaxation' for a in result['actions'])
    assert (model/'ADJUST_CORRECTIONS').read_text()==text


def test_output_only_mode_cannot_be_run_as_main_success(auto_workspace):
    model,make_plan=auto_workspace
    (model/'IN_ITS').write_text((model/'IN_ITS').read_text()+'T [FINAL_OUTPUT_ONLY]\n')
    # build_run_plan returns a reviewable refusal before any native process.
    from cmfgen_viewer.runner.recipe import build_run_plan
    plan=build_run_plan(model,stage='main',cmfgen_root=model.parent/'cmf',atomic_root=model.parent/'atomic')
    assert not plan['ready']
    assert any('output-only native mode' in e for e in plan['errors'])


def test_population_cycle_handles_native_interleaved_depth_chunks(tmp_path):
    path=tmp_path/'STEQ_VALS'
    with path.open('w') as f:
        for value in [.04,-.04,.04]:
            f.write(' STEQ SOLUTION ARRAY\n\n')
            for depth in range(1,26,10):
                for var in range(1,5):
                    row=[-value/100 if var==1 else 1e-8]*min(10,26-depth)
                    f.write(f'{var}({depth:3})# '+' '.join(map(str,row))+'\n')
    result=population_cycle(path,0,4,25,.02)
    assert result['coordinates']==25 and result['depth_end']==25


def test_population_trial_requires_remaining_followup_budget(convergence_workspace):
    model,plan=convergence_workspace
    before=(model/'VADAT').read_bytes()
    result=run_plan(plan('tail_relax',max_iterations=5))
    assert result['status']=='limit_reached',result
    assert not result['actions']
    assert not (model/'ADJUST_CORRECTIONS').exists()
    assert (model/'VADAT').read_bytes()==before


@pytest.mark.parametrize('mode,phase',[('tail_relax','population_relaxation_check'),('tail_grid','transfer_refinement_check')])
def test_interrupted_convergence_trial_restores_accepted_state(convergence_workspace,mode,phase):
    model,plan=convergence_workspace
    before=(model/'VADAT').read_bytes();saved={}
    def interrupt(event):
        if event['event']=='auto_attempt' and event['phase']==phase:
            saved['pointer']=(model/'POINT1').read_bytes()
            raise KeyboardInterrupt()
    result=run_plan(plan(mode),interrupt)
    assert result['status']=='cancelled'
    assert (model/'POINT1').read_bytes()==saved['pointer']
    assert (model/'VADAT').read_bytes()==before
    assert not (model/'ADJUST_CORRECTIONS').exists()


def test_source_comparison_reset_requires_audited_physical_baseline(tmp_path):
    from cmfgen_viewer.runner.auto.convergence_remedies import _validate
    from cmfgen_viewer.runner.auto.decisions import Context
    from cmfgen_viewer.core.errors import RunnerError
    context=Context(tmp_path,'success',{}, {}, {}, {'records':[{},{}],'source_changed':True}, [],'iterate',[],'')
    with pytest.raises(RunnerError,match='audited physical baseline'):
        _validate(context,{})
