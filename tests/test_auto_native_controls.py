"""Native lambda release must survive auto boundaries without hiding edits."""
from pathlib import Path

import pytest

from test_runner_auto import auto_workspace
from test_auto_hydro import hydro_workspace
from cmfgen_viewer.runner.auto.diagnostics import control_value
from cmfgen_viewer.runner.auto.hydro import capture_controls, native_updates
from cmfgen_viewer.runner.run import run_plan
from cmfgen_viewer.core.errors import RunnerError

pytestmark = [pytest.mark.slow, pytest.mark.stub_process_scan]


TRANSITION = (
    'Current great iteration count is 16\nLAMBDA iteration used\n'
    'Maximm changes as returned by SOLVEBA_V13 is 28.68\n'
    'Current great iteration count is 17\nBA matrix computed\n'
    'Maximm changes as returned by SOLVEBA_V13 is 10000000\n'
    'Current great iteration count is 18\nLAMBDA iteration used\n'
    'Maximm changes as returned by SOLVEBA_V13 is 70054\n'
)


@pytest.mark.parametrize('automatic', ['T [DO_LAM_AUTO]\n', ''])
def test_native_lambda_release_accepts_rebound_and_native_formatting(tmp_path, automatic):
    original = '20 [NUM_ITS]  \n   T    [DO_LAM_IT] ! lambda   \n' + automatic
    current = '20 [NUM_ITS]\nF       [DO_LAM_IT] ! lambda\n' + automatic
    path = tmp_path/'IN_ITS'
    path.write_text(original)
    before = capture_controls(tmp_path)
    path.write_text(current)

    adopted = native_updates(tmp_path, TRANSITION, before)

    assert adopted == {'IN_ITS': {'before': original, 'after': current}}
    assert path.read_text() == current


@pytest.mark.parametrize('fault', [
    'auto_disabled', 'no_lambda', 'no_full', 'threshold', 'missing_metric',
    'counter_gap', 'extra_value', 'extra_comment', 'duplicate', 'reverse',
])
def test_native_lambda_release_rejects_unproven_or_unrelated_edits(tmp_path, fault):
    original = '20 [NUM_ITS]\nT [DO_LAM_IT]\nT [DO_LAM_AUTO]\nT [DO_T_AUTO]\n'
    if fault == 'auto_disabled':
        original = original.replace('T [DO_LAM_AUTO]', 'F [DO_LAM_AUTO]')
    if fault == 'reverse':
        original = original.replace('T [DO_LAM_IT]', 'F [DO_LAM_IT]')
    path = tmp_path/'IN_ITS'
    path.write_text(original)
    before = capture_controls(tmp_path)
    current = original.replace('T [DO_LAM_IT]', 'F [DO_LAM_IT]')
    text = TRANSITION
    if fault == 'no_lambda':
        text = text.replace('LAMBDA iteration used', 'BA matrix computed')
    elif fault == 'no_full':
        text = text.replace('BA matrix computed', 'LAMBDA iteration used')
    elif fault == 'threshold':
        text = text.replace('28.68', '50.0')
    elif fault == 'missing_metric':
        text = text.replace('10000000', 'NaN')
    elif fault == 'counter_gap':
        text = text.replace('count is 17', 'count is 19')
    elif fault == 'extra_value':
        current = current.replace('T [DO_T_AUTO]', 'F [DO_T_AUTO]')
    elif fault == 'extra_comment':
        current += '! unrelated user comment\n'
    elif fault == 'duplicate':
        current += 'F [DO_LAM_IT]\n'
    elif fault == 'reverse':
        current = current.replace('F [DO_LAM_IT]', 'T [DO_LAM_IT]')
    path.write_text(current)

    with pytest.raises(RunnerError, match='IN_ITS|Ambiguous controls'):
        native_updates(tmp_path, text, before)
    assert path.read_text() == current


@pytest.fixture
def switching_workspace(auto_workspace):
    model, plan = auto_workspace
    (model/'IN_ITS').write_text('20 [NUM_ITS]\nT [DO_LAM_IT]\nT [DO_LAM_AUTO]\nT [DO_T_AUTO]\n')
    exe = model.parent/'cmf/exe/cmfgen_dev.exe'
    code = exe.read_text().replace("if mode=='lambda':", "if get('IN_ITS','DO_LAM_IT','F')=='T' and n==0:")
    code += """
with (p/'input-trace').open('a') as trace:
 trace.write(get('IN_ITS','DO_LAM_IT','F')+'\\n')
if attempt==1:
 text=(p/'IN_ITS').read_text().replace('T [DO_LAM_IT]','F [DO_LAM_IT]')
 (p/'IN_ITS').write_text(text)
"""
    exe.write_text(code)
    return model, plan, exe


def test_native_lambda_release_continues_and_independently_verifies(switching_workspace):
    model, plan, _exe = switching_workspace

    result = run_plan(plan())

    assert result['status'] == 'succeeded', result
    assert [a['phase'] for a in result['attempts']] == ['iterate', 'verify']
    update = result['attempts'][0]['native_control_updates']['IN_ITS']
    assert '20 [NUM_ITS]' in update['before'] and 'T [DO_LAM_IT]' in update['before']
    assert '20 [NUM_ITS]' in update['after'] and 'F [DO_LAM_IT]' in update['after']
    assert (model/'input-trace').read_text().splitlines() == ['T', 'F']
    assert control_value(model, 'IN_ITS', 'NUM_ITS') == '20'
    assert control_value(model, 'IN_ITS', 'DO_LAM_IT') == 'F'
    assert (Path(result['recovery_directory'])/'IN_ITS').read_bytes() == (model/'IN_ITS').read_bytes()
    assert result['attempts'][-1]['evidence']['fresh_verified']


def test_full_solve_rebound_does_not_turn_native_release_into_convergence(switching_workspace):
    model, plan, exe = switching_workspace
    code = exe.read_text().replace('and n==0:', 'and n in (0,2):')
    code = code.replace("  out+=f'Current great iteration count is {it}\\n'",
                        "  if attempt==1:value=[28.68,10000000,70054][n]\n"
                        "  out+=f'Current great iteration count is {it}\\n'")
    exe.write_text(code)

    result = run_plan(plan())

    assert result['status'] == 'succeeded', result
    assert [a['phase'] for a in result['attempts']] == ['iterate', 'iterate', 'verify']
    first = result['attempts'][0]
    assert first['native_control_updates']['IN_ITS']
    assert not first['evidence']['candidate']
    assert [r['lambda_iteration'] for r in first['evidence']['records']] == [True, False, True]
    assert first['evidence']['records'][-1]['solver_maximum_change'] == 70054
    assert (model/'input-trace').read_text().splitlines() == ['T', 'F', 'F']


def test_unrelated_edit_alongside_native_release_still_stops_auto(switching_workspace):
    model, plan, exe = switching_workspace
    with exe.open('a') as stream:
        stream.write("with (p/'IN_ITS').open('a') as stream:stream.write('! user edit\\n')\n")

    result = run_plan(plan())

    assert result['status'] == 'needs_review', result
    assert 'Unexpected IN_ITS edit' in result['reason']
    assert len(result['attempts']) == 1
    assert '! user edit' in (model/'IN_ITS').read_text()


def test_failed_provisional_followup_restores_iteration_controls(hydro_workspace):
    model, plan, _original = hydro_workspace
    original = '20 [NUM_ITS]\nT [DO_LAM_IT]\nT [DO_LAM_AUTO]\n'
    (model/'IN_ITS').write_text(original)
    exe = model.parent/'cmf/exe/cmfgen_dev.exe'
    code = exe.read_text().replace("if mode=='lambda':", "if mode=='lambda' or (done and stop=='T' and n==0):")
    code += """
if done and stop=='T':
 (p/'IN_ITS').write_text((p/'IN_ITS').read_text().replace('T [DO_LAM_IT]','F [DO_LAM_IT]'))
"""
    exe.write_text(code)

    result = run_plan(plan('hydro_unphysical'))

    assert result['status'] == 'needs_review', result
    assert result['attempts'][-1]['native_control_updates']['IN_ITS']
    assert result['provisional_recovery_rolled_back'] == 'hydro_bootstrap'
    assert (model/'IN_ITS').read_text() == original
    assert (Path(result['recovery_directory'])/'IN_ITS').read_text() == original


@pytest.mark.parametrize('factor', [.5, 2.0])
def test_native_xray_adjustment_requires_matching_factors_and_enabled_controls(tmp_path,factor):
    path=tmp_path/'VADAT'
    original='T [INC_XRAYS]\nT [SCL_XLUM]\nF [XSLOW]\n1 [FIL_FAC_1]\n2 [FIL_FAC_2]\n'
    path.write_text(original);before=capture_controls(tmp_path)
    text=('Current great iteration count is 1\nBA matrix computed\n'
          'Maximm changes as returned by SOLVEBA_V13 is 0.01\n'
          f'XRAY_NORMALIZATION_FACTOR: {factor}\n')
    path.write_text(original.replace('1 [FIL_FAC_1]',f'{factor} [FIL_FAC_1]').replace('2 [FIL_FAC_2]',f'{2*factor} [FIL_FAC_2]'))
    adopted=native_updates(tmp_path,text,before)
    assert adopted['VADAT']['xray_normalization']['requires_stable_source_verification']
    with pytest.raises(RunnerError,match='normalization evidence'):
        native_updates(tmp_path,text.replace('XRAY_NORMALIZATION_FACTOR:','unrecognized:'),before)
    path.write_text(path.read_text().replace(f'{2*factor} [FIL_FAC_2]','77 [FIL_FAC_2]'))
    with pytest.raises(RunnerError,match='logged native multiplier'):
        native_updates(tmp_path,text,before)


@pytest.mark.parametrize('changed_attempt',[1,2])
def test_xray_source_change_cannot_complete_fresh_verification(auto_workspace,changed_attempt):
    model,plan=auto_workspace
    (model/'VADAT').write_text((model/'VADAT').read_text()+'T [INC_XRAYS]\nT [SCL_XLUM]\nF [XSLOW]\n1 [FIL_FAC_1]\n2 [FIL_FAC_2]\n')
    exe=model.parent/'cmf/exe/cmfgen_dev.exe'
    exe.write_text(exe.read_text()+f'''
if attempt=={changed_attempt}:
 text=(p/'VADAT').read_text().replace('1 [FIL_FAC_1]','0.5 [FIL_FAC_1]').replace('2 [FIL_FAC_2]','1.0 [FIL_FAC_2]')
 (p/'VADAT').write_text(text)
 with (p/'OUTGEN').open('a') as f:f.write('XRAY_NORMALIZATION_FACTOR: 0.5\\n')
''')
    result=run_plan(plan())
    assert result['status']=='succeeded',result
    changed=result['attempts'][changed_attempt-1]
    assert changed['evidence']['source_changed']
    assert not changed['evidence']['candidate'] and not changed['evidence']['fresh_verified']
    assert result['attempts'][-1]['attempt']>changed_attempt
    assert result['attempts'][-1]['phase']=='verify'
    assert result['attempts'][-1]['evidence']['fresh_verified']


@pytest.mark.parametrize('extra,marker_after,max_iterations,expected', [
    (1, 2, 50, 'succeeded'),
    (1, None, 50, 'succeeded'),
    (2, 2, 50, 'succeeded'),
    (1, 4, 50, 'succeeded'),
    (1, 2, 3, 'limit_reached'),
    (1, 2, 4, 'limit_reached'),
])
def test_native_schedule_extension_uses_shared_budget(
        auto_workspace, extra, marker_after, max_iterations, expected):
    model, plan = auto_workspace
    original = (model/'VADAT').read_text() + (
        'T [INC_XRAYS]\nT [SCL_XLUM]\nF [XSLOW]\n1 [FIL_FAC_1]\n2 [FIL_FAC_2]\n')
    (model/'VADAT').write_text(original)
    exe = model.parent/'cmf/exe/cmfgen_dev.exe'
    code = exe.read_text().replace('start=int(', f'if attempt==1:count+={extra}\nstart=int(')
    code = code.replace("  sol.write(' STEQ SOLUTION ARRAY\\n')",
        f"  if attempt==1 and n+1=={marker_after!r}:out+='XRAY_NORMALIZATION_FACTOR: 0.5\\n'\n"
        "  if attempt==1 and n==count-1:out+='LAMBDA iteration used\\nTemperature held fixed at all depths.\\n'\n"
        "  sol.write(' STEQ SOLUTION ARRAY\\n')")
    if marker_after is not None:
        code += """
if attempt==1:
 text=(p/'VADAT').read_text().replace('1 [FIL_FAC_1]','0.5 [FIL_FAC_1]').replace('2 [FIL_FAC_2]','1.0 [FIL_FAC_2]')
 (p/'VADAT').write_text(text)
"""
    exe.write_text(code)

    events = []
    result = run_plan(plan(max_iterations=max_iterations), events.append)

    assert result['status'] == expected, result
    first = result['attempts'][0]
    assert first['charged_iterations'] == 3+extra
    assert result['iterations_used'] == sum(a['charged_iterations'] for a in result['attempts'])
    assert first['native_iteration_extension']['actual'] == 3+extra
    extension = next(e for e in events if e['event'] == 'auto_native_extension')
    assert extension['requested'] == 3 and extension['actual'] == 3+extra
    if max_iterations >= 3+extra:
        if marker_after is not None:
            assert first['evidence']['source_changed']
            assert '0.5 [FIL_FAC_1]' in (model/'VADAT').read_text()
        else:
            assert not first['evidence'].get('source_changed')
        assert not first['evidence']['candidate'] and not first['evidence']['fresh_verified']
        assert first['evidence']['records'][-1]['lambda_iteration']
        assert int((model/'POINT1').read_text().splitlines()[1].split()[1]) >= 3+extra
        if expected == 'succeeded':
            assert result['attempts'][-1]['phase'] == 'verify'
            assert result['attempts'][-1]['evidence']['fresh_verified']
        else:
            assert len(result['attempts']) == 1
    else:
        assert first['checkpoint_restored']
        assert not (model/'POINT1').exists()
        assert (model/'VADAT').read_text() == original
        if max_iterations == 3:
            assert 'shared automatic iteration budget' in result['reason']


@pytest.mark.parametrize('fault', ['stale', 'counter_mismatch'])
def test_longer_native_batch_still_requires_fresh_coherent_outputs(auto_workspace, fault):
    model, plan = auto_workspace
    assert run_plan(plan())['status'] == 'succeeded'
    baseline = {n: (model/n).read_bytes() for n in ('POINT1', 'POINT2', 'SCRTEMP')}
    (model/'attempts.txt').unlink()
    exe = model.parent/'cmf/exe/cmfgen_dev.exe'
    code = exe.read_text().replace('start=int(', 'if attempt==1:count+=2\nstart=int(')
    if fault == 'counter_mismatch':
        code += "\n(p/'POINT1').write_text((p/'POINT1').read_text().replace(str(start+count-1)+' 1 -1000',str(start+count)+' 1 -1000'))\n"
    exe.write_text(code)

    result = run_plan(plan('stale' if fault == 'stale' else 'good'))

    assert result['status'] == 'needs_review', result
    assert result['attempts'][0]['checkpoint_restored']
    assert all((model/name).read_bytes() == data for name, data in baseline.items())


@pytest.mark.parametrize('edited', [False, True])
def test_deferred_xray_normalization_cannot_authorize_source_edits(tmp_path, edited):
    path = tmp_path/'VADAT'
    original = ('T [INC_XRAYS]\nT [SCL_XLUM]\nF [XSLOW]\n'
                '1 [FIL_FAC_1]\n2 [FIL_FAC_2]\n')
    path.write_text(original)
    before = capture_controls(tmp_path)
    text = ('Current great iteration count is 116\nLAMBDA iteration used\n'
            'Temperature held fixed at all depths.\n'
            'Maximm changes as returned by SOLVEBA_V13 is 97.50728\n'
            'XRAY_NORMALIZATION_DEFERRED: require fresh full variable-T solve\n')
    if edited:
        path.write_text(original.replace('1 [FIL_FAC_1]', '1.47624 [FIL_FAC_1]'))
        with pytest.raises(RunnerError, match='VADAT|normalization evidence'):
            native_updates(tmp_path, text, before)
    else:
        assert native_updates(tmp_path, text, before) == {}
        assert path.read_text() == original
