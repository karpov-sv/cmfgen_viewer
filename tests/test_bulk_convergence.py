"""Temperature, electron density, ion fractions and T/T(grey) behind the convergence panel."""
import os
import time

import pytest

from cmfgen_viewer.model import bulk_convergence as bc
from cmfgen_viewer.model.convergence import _bulk_card, bulk_plots
from cmfgen_viewer.model.quality import inspect_quality, step_trend
from test_checkpoint_health import checkpoint_bytes

ND, NT = 2, 5  # HI with two levels, its next ion, Ne and T.


def _model(tmp_path):
    (tmp_path / 'MODEL').write_text(
        f'           {ND}     !Number of depth points\n'
        f'           {NT}     !Total number of variables\n\n'
        ' Species          N_F   N_S      Z      Gion     Mass      At.    No.    Eqn.   ISPEC    ID    Last level\n'
        ' HI                30     2     1.0      1.0      1.0      1.0      1       1      1     1    30___\n\f')
    (tmp_path / 'MODEL_SPEC').write_text(f'{ND} [ND]\n1 [NC]\n{ND + 1} [NP]\n')
    (tmp_path / 'VADAT').write_text('F [DO_HYDRO]\n')
    return tmp_path


def _array(changes):
    """One STEQ SOLUTION ARRAY; changes maps variable -> percent change per depth."""
    rows = ''.join(f'{v:5d}( 1)#  ' + '  '.join(f'{-value / 100:.4E}' for value in changes.get(v, [0.0] * ND)) + '\n'
                   for v in range(1, NT + 1))
    return ' STEQ SOLUTION ARRAY\n\n' + rows


def _record(iteration, changes=None, *, lam=False, fixed=False):
    """An iteration whose printed largest increase/decrease are those of ``changes``, as SOLVEBA prints them."""
    values = [(value, depth + 1) for row in (changes or {}).values() for depth, value in enumerate(row)]
    increase = max(values + [(0.0, 1)])
    decrease = max([(-value, depth) for value, depth in values] + [(0.0, 1)])
    return {'global_iteration': iteration, 'run_iteration': iteration, 'lambda_iteration': lam,
            'temperature_fixed': fixed or lam,
            'maximum_increase_percent': float(f'{increase[0]:.2e}'), 'maximum_increase_depth': increase[1],
            'maximum_decrease_percent': float(f'{decrease[0]:.2e}'), 'maximum_decrease_depth': decrease[1]}


@pytest.fixture(autouse=True)
def fresh_cache():
    bc._SOLUTIONS.clear()
    bc._CHECKPOINTS.clear()
    bc._SIGNIFICANT.clear()


def test_model_layout_names_levels_next_ions_and_structure(tmp_path):
    layout = bc.model_layout(_model(tmp_path))
    assert (layout['nd'], layout['nt']) == (ND, NT)
    assert bc.variable_name(layout, 2) == ('HI', 2)
    assert bc.variable_name(layout, 3) == ('HI (next ion)', None)
    assert bc.variable_name(layout, NT - 1) == ('Ne', None)
    assert bc.variable_name(layout, NT) == ('T', None)


def test_model_layout_rejects_inconsistent_headers(tmp_path):
    model = _model(tmp_path)
    (model / 'MODEL').write_text((model / 'MODEL').read_text().replace(f'{NT}     !Total', f'{NT + 1}     !Total'))
    assert bc.model_layout(model) is None


def test_bulk_steps_pair_arrays_with_completed_iterations_and_grow_incrementally(tmp_path):
    model = _model(tmp_path)
    started = time.time() - 5
    first, second, third = ({NT: [0.5, -2.0], NT - 1: [0.1, 0.3]}, {NT - 1: [0.05, 0.02]}, {NT: [0.25, 0.1]})
    (model / 'STEQ_VALS').write_text(_array(first) + _array(second))
    records = [_record(1, first), _record(2, second, lam=True), {'global_iteration': 3, 'run_iteration': 3}]
    bulk = bc.bulk_steps(model, records, started)
    assert bulk['available'] and not bulk['limited'] and not bulk['pending_iteration']
    assert [(s['global_iteration'], s['mode'], s['temperature_percent'], s['temperature_depth'])
            for s in bulk['steps']] == [(1, 'variable T', 2.0, 2), (2, 'Lambda', 0.0, 1)]
    assert bulk['steps'][0]['electron_percent'] == pytest.approx(0.3)
    with (model / 'STEQ_VALS').open('a') as stream:
        stream.write(_array(third))
    bulk = bc.bulk_steps(model, records[:2] + [_record(3, third)], started)
    assert [s['temperature_percent'] for s in bulk['steps']] == [2.0, 0.0, 0.25]


def test_bulk_steps_withhold_an_iteration_whose_array_is_not_written_yet(tmp_path):
    # CMFGEN prints the correction summary before writing the solution array.
    model = _model(tmp_path)
    first, second, third = ({NT: [0.5, -2.0]}, {NT: [0.3, 1.0]}, {NT: [0.2, 0.1]})
    (model / 'STEQ_VALS').write_text(_array(first) + _array(second))
    records = [_record(1, first), _record(2, second), _record(3, third)]
    bulk = bc.bulk_steps(model, records, time.time() - 5)
    assert bulk['pending_iteration'] is True
    assert [(s['global_iteration'], s['temperature_percent']) for s in bulk['steps']] == [(1, 2.0), (2, 1.0)]


def test_bulk_steps_refuse_an_array_matching_no_recorded_iteration(tmp_path):
    model = _model(tmp_path)
    (model / 'STEQ_VALS').write_text(_array({NT: [0.5, -2.0]}))
    bulk = bc.bulk_steps(model, [_record(1, {NT: [9.0, 0.0]})], time.time() - 5)
    assert not bulk['available'] and 'does not match' in bulk['reason']


def test_rewritten_solution_files_are_reread(tmp_path):
    model = _model(tmp_path)
    started = time.time() - 5
    (model / 'STEQ_VALS').write_text(_array({NT: [1.0, 0.0]}))
    assert bc.bulk_steps(model, [_record(1, {NT: [1.0, 0.0]})], started)['steps'][0]['temperature_percent'] == 1.0
    # Same size, new content: not an append.
    (model / 'STEQ_VALS').write_text(_array({NT: [9.0, 0.0]}))
    assert bc.bulk_steps(model, [_record(1, {NT: [9.0, 0.0]})], started)['steps'][0]['temperature_percent'] == 9.0
    # Earlier bytes rewritten while the file also grew.
    (model / 'STEQ_VALS').write_text(_array({NT: [7.0, 0.0]}) + _array({NT: [3.0, 0.0]}))
    steps = bc.bulk_steps(model, [_record(1, {NT: [7.0, 0.0]}), _record(2, {NT: [3.0, 0.0]})], started)['steps']
    assert [s['temperature_percent'] for s in steps] == pytest.approx([7.0, 3.0])


def test_incomplete_model_directories_make_checkpoint_evidence_unavailable(tmp_path):
    model = _model(tmp_path)
    (model / 'POINT1').write_text('28-Feb-2004 !Format date\n2 2 1 -1000 T\n')
    (model / 'SCRTEMP').write_bytes(checkpoint_bytes(nd=ND, nt=NT))
    (model / 'VADAT').unlink()
    changes = {1: [40.0, 3.0], NT: [0.2, 0.1]}
    (model / 'STEQ_VALS').write_text(_array(changes))
    bulk = bc.bulk_steps(model, [_record(1, changes)], time.time() - 5)
    assert bc.checkpoint_temperatures(model) == []
    assert [(e['ion'], e['fraction']) for e in bc.dominant_corrections(model, bulk)] == [('HI', None)]


def test_bulk_steps_refuse_misaligned_or_stale_arrays(tmp_path):
    model = _model(tmp_path)
    (model / 'STEQ_VALS').write_text(_array({NT: [1.0, 0.5]}))
    misaligned = bc.bulk_steps(model, [_record(1, {NT: [1.0, 0.5]}, fixed=True)], time.time() - 5)
    assert not misaligned['available'] and 'line up' in misaligned['reason']
    # T held fixed at some depths only, or a Lambda iteration with variable T (CMFGEN only
    # fixes T when it prints "Temperature held fixed"), pairs normally.
    (model / 'STEQ_VALS').write_text(_array({NT: [1.0, 0.0]}))
    assert bc.bulk_steps(model, [_record(1, {NT: [1.0, 0.0]}, fixed=True)], time.time() - 5)['available']
    lam = _record(1, {NT: [1.0, 0.0]}, lam=True)
    lam['temperature_fixed'] = False
    (model / 'STEQ_VALS').write_text(_array({NT: [1.0, 0.5]}))
    lam = {**lam, **_record(1, {NT: [1.0, 0.5]}), 'lambda_iteration': True}
    paired = bc.bulk_steps(model, [lam], time.time() - 5)
    assert paired['available'] and paired['steps'][0]['mode'] == 'Lambda'
    old = time.time() - 3600
    os.utime(model / 'STEQ_VALS', (old, old))
    stale = bc.bulk_steps(model, [_record(1, {NT: [1.0, 0.5]})], time.time() - 5)
    assert not stale['available'] and 'predates' in stale['reason']


def test_dominant_corrections_report_one_entry_per_ion_with_its_fraction(tmp_path):
    model = _model(tmp_path)
    (model / 'POINT1').write_text('28-Feb-2004 !Format date\n2 2 1 -1000 T\n')
    (model / 'SCRTEMP').write_bytes(checkpoint_bytes(nd=ND, nt=NT))
    changes = {1: [40.0, 3.0], 2: [-60.0, 1.0], 3: [5.0, 1.0], NT: [0.2, 0.1]}
    (model / 'STEQ_VALS').write_text(_array(changes))
    bulk = bc.bulk_steps(model, [_record(2, changes)], time.time() - 5)
    entries = bc.dominant_corrections(model, bulk)
    assert [(e['ion'], e['level'], e['depth'], e['change_percent']) for e in entries] == [
        ('HI', 2, 1, -60.0), ('HI (next ion)', None, 1, 5.0)]
    # checkpoint_bytes gives every population 1e7: two HI levels and the next ion.
    assert entries[0]['fraction'] == pytest.approx(2 / 3) and entries[0]['trace'] is False
    assert entries[1]['fraction'] == pytest.approx(1 / 3)
    temperatures = bc.checkpoint_temperatures(model)
    assert [t['record'] for t in temperatures] == [1, 2]
    assert temperatures[-1]['temperature'] == pytest.approx([1.0e4, 2.0e4])


def test_grey_ratios_come_from_a_current_grey_scaling_file(tmp_path):
    (tmp_path / 'GREY_SCL_FACOUT').write_text(
        '!\n!  Log(Tau)  T/T(grey)  T(10^4 K)  L\n!\n 3\n -2.0 3.0 0.5 1\n 0.3 1.12 2.0 2\n 1.5 1.01 4.0 3\n')
    assert bc.grey_ratios(tmp_path, time.time() - 5) == [(-2.0, 3.0), (0.3, 1.12), (1.5, 1.01)]
    old = time.time() - 3600
    os.utime(tmp_path / 'GREY_SCL_FACOUT', (old, old))
    assert bc.grey_ratios(tmp_path, time.time() - 5) == []


@pytest.mark.parametrize(('values', 'trend'), [
    ([0.76, 0.48, 0.29, 0.2], 'shrinking'), ([0.1, 0.2, 0.4], 'growing'), ([0.3, 0.31, 0.2], 'mixed'),
    ([0.3, 0.2], None), ([0.0, 0.3, 0.0, 0.2, 0.1], 'shrinking')])
def test_step_trend(values, trend):
    assert step_trend(values) == trend


def test_card_and_plots_summarise_structural_convergence(tmp_path):
    steps = [{'global_iteration': i, 'mode': 'variable T', 'temperature_percent': t, 'temperature_depth': 17,
              'electron_percent': t, 'electron_depth': 25} for i, t in ((25, 0.48), (26, 0.29), (27, 0.2))]
    records = [{'global_iteration': 27, 'luminosity_generated': 1.48e6, 'luminosity_target': 1.3e6,
                'spectrum_latest_change_percent': 2.5}]
    card = _bulk_card({'available': True, 'steps': steps}, records)
    assert card['value'] == 'ΔT 0.2% · ΔNe 0.2% · L/L* 1.138 · spectrum 2.5%'
    assert 'shrinking over the last three variable-T solves (0.48% → 0.29% → 0.2%)' in card['detail']
    temperatures = [{'record': 1, 'temperature': [5000.0, 9000.0]}, {'record': 2, 'temperature': [4900.0, 9000.0]}]
    plots = bulk_plots({'available': True, 'steps': steps}, temperatures, [(-2.0, 3.0), (0.3, 1.12)])
    titles = [p['title'] for p in plots]
    assert titles[0] == 'Temperature and electron-density corrections'
    assert [len(p['data']) for p in plots] == [2, 4, 2, 1]
    assert plots[3]['data'][0]['y'] == pytest.approx([-2.0, 0.0])
    # Runner journals keep per-run T/Ne steps; checkpoint and grey plots have no earlier-run history.
    assert [p.get('history_key') for p in plots] == ['structural_data', None, None, None]
    assert bulk_plots({'available': False}, [], [])[0]['data'] == []


def test_quality_reports_structure_trace_corrections_grey_and_luminosity_jump(tmp_path):
    model = _model(tmp_path)
    started = time.time() - 5
    (model / 'POINT1').write_text('28-Feb-2004 !Format date\n2 2 1 -1000 T\n')
    (model / 'SCRTEMP').write_bytes(checkpoint_bytes(nd=ND, nt=NT))
    changes = {2: [-60.0, 1.0], NT: [0.4, 0.1], NT - 1: [0.2, 0.1]}
    (model / 'STEQ_VALS').write_text(_array(changes))
    (model / 'GREY_SCL_FACOUT').write_text('!\n 2\n -2.0 3.0 0.5 1\n 0.3 1.12 2.0 2\n')
    (model / 'OBSFLUX').write_text(' Normalized luminosity check (normalized by L[ND])\n\n   1.15E+00  1.00E+00\n')
    (model / 'MEANOPAC').write_text('   R   I   Tau(Ross)\n 2.0  1  0.5\n 1.0  2  40.0\n')
    checks = {c['code']: c for c in inspect_quality(model, [_record(1, changes)], '', started, None, {})['checks']}
    assert checks['bulk_corrections']['level'] == 'info'
    assert checks['bulk_corrections']['detail'].startswith('Largest temperature correction 0.4% at depth 1')
    assert 'HI level 2 -60% at depth 1 (ion fraction 0.67)' in checks['dominant_corrections']['detail']
    assert 'not negligible' in checks['dominant_corrections']['detail']
    assert checks['deep_grey']['level'] == 'warning' and '1.12 at log τ = 0.3' in checks['deep_grey']['detail']
    assert 'between depths 1 and 2 (τRoss 0.5–40)' in checks['luminosity_depth']['detail']


def test_parser_cache_identifies_large_dependencies_without_reading_them(tmp_path, monkeypatch):
    from cmfgen_viewer import parsers
    small, large = tmp_path / 'MODEL', tmp_path / 'STEQ_VALS'
    small.write_bytes(b'x' * 10)
    large.write_bytes(b'x' * (parsers.DIGEST_DEPENDENCY_BYTES + 1))
    read = []
    monkeypatch.setattr(parsers, '_file_digest', lambda path: read.append(path.name) or 'digest')
    first = parsers._dependency_digest(large, large.stat())
    assert parsers._dependency_digest(small, small.stat()) == 'digest' and read == ['MODEL']
    large.write_bytes(b'y' * (parsers.DIGEST_DEPENDENCY_BYTES + 1))  # Same size, rewritten.
    assert parsers._dependency_digest(large, large.stat()) != first


def test_repeated_maxima_withhold_an_ambiguous_pairing(tmp_path):
    # Identical population maxima but different temperature corrections; the
    # second iteration's array is still being written.
    model = _model(tmp_path)
    started = time.time() - 5
    first, second = {1: [40.0, 3.0], NT: [1.0, 0.0]}, {1: [40.0, 3.0], NT: [0.2, 0.0]}
    (model / 'STEQ_VALS').write_text(_array(first))
    bulk = bc.bulk_steps(model, [_record(1, first), _record(2, second)], started)
    assert not bulk['available'] and 'cannot be assigned' in bulk['reason']
    # A distinguishable iteration settles the pairing.
    third = {1: [25.0, 3.0], NT: [0.1, 0.0]}
    with (model / 'STEQ_VALS').open('a') as stream:
        stream.write(_array(second) + _array(third))
    bulk = bc.bulk_steps(model, [_record(1, first), _record(2, second), _record(3, third)], started)
    assert [(s['global_iteration'], s['temperature_percent']) for s in bulk['steps']] == [(1, 1.0), (2, 0.2), (3, 0.1)]


def test_tied_maxima_accept_the_depth_native_solveba_prints(tmp_path):
    # SOLVEBA scans depth by depth and reports depth 1; the file lists HI level 1
    # (largest at depth 2) before HI level 2 (largest at depth 1).
    model = _model(tmp_path)
    changes = {1: [0.0, 40.0], 2: [40.0, 0.0], NT: [0.5, 0.1]}
    (model / 'STEQ_VALS').write_text(_array(changes))
    record = {**_record(1, changes), 'maximum_increase_depth': 1}
    bulk = bc.bulk_steps(model, [record], time.time() - 5)
    assert bulk['available'] and bulk['steps'][0]['temperature_percent'] == 0.5
    assert not bc.bulk_steps(model, [{**record, 'maximum_increase_depth': 3}], time.time() - 5)['available']


def _outgen(records):
    text = 'Model started on: 01-Jan-2026 00:00:00\n'
    for r in records:
        text += f"Current great iteration count is {r['global_iteration']}\n"
        for direction in ('increase', 'decrease'):
            text += (f"Maximum % {direction} at depth {r[f'maximum_{direction}_depth']} is "
                     f"{r[f'maximum_{direction}_percent']:.2E} (BA computed) --- iteration {r['global_iteration']}\n")
        text += 'Maximm changes as returned by SOLVEBA_V13 is 1.0\n'
    return text


def test_run_steps_ignore_arrays_written_before_the_run_started(tmp_path):
    from cmfgen_viewer.model.convergence import structural_steps_since
    model = _model(tmp_path)
    earlier, current = {NT: [0.5, -2.0]}, {NT: [0.25, 0.1]}
    (model / 'STEQ_VALS').write_text(_array(earlier))
    offset = (model / 'STEQ_VALS').stat().st_size
    with (model / 'STEQ_VALS').open('a') as stream:
        stream.write(_array(current))
    # Iteration 6 prints what the earlier run's array holds, but its own array was never written.
    (model / 'OUTGEN').write_text(_outgen([_record(6, earlier), _record(7, current)]))
    assert [s['global_iteration'] for s in structural_steps_since(model, 0)['steps']] == [6, 7]
    steps = structural_steps_since(model, offset)['steps']
    assert [(s['global_iteration'], s['temperature_percent']) for s in steps] == [(7, 0.25)]
    assert structural_steps_since(model, offset + 10**6) == {'steps': [], 'reason': 'STEQ_VALS was replaced during the run.'}


def test_restored_run_uses_the_steps_its_journal_recorded(tmp_path):
    import json
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = _model(tmp_path)
    kept, undone = {NT: [0.5, -2.0]}, {NT: [40.0, 0.1]}
    log = _outgen([_record(6, kept)])
    # The rolled-back attempt appended its array; rollback restored OUTGEN only.
    (model / 'STEQ_VALS').write_text(_array(kept) + _array(undone))
    (model / 'OUTGEN').write_text(log)
    assert not inspect_model_convergence(model)['bulk']['available']
    journal = model / '.cmfgen-runs/20260101T000000Z-aaaaaaaa'
    (journal / 'main').mkdir(parents=True)
    (journal / 'main/OUTGEN').write_text(log)
    steps = [{'global_iteration': 6, 'mode': 'variable T', 'temperature_percent': 2.0, 'temperature_depth': 2,
              'electron_percent': 0.5, 'electron_depth': 1},
             {'global_iteration': 7, 'mode': 'variable T', 'temperature_percent': 40.0, 'temperature_depth': 1,
              'electron_percent': 0.1, 'electron_depth': 1}]
    (journal / 'result.json').write_text(json.dumps({'structural_steps': {'steps': steps}}))
    state = inspect_model_convergence(model)
    assert state['bulk']['available'] and state['bulk']['journal'] == journal.name
    plot = next(p for p in state['plots'] if p['title'] == 'Temperature and electron-density corrections')
    assert plot['data'][0]['x'] == [6]  # Only iterations the restored log completed.
    card = next(c for c in state['cards'] if c.get('kind') == 'structural')
    assert 'ΔT 2%' in card['value'] and 'later attempt' in card['detail']
    codes = [check['code'] for check in state['quality']['checks']]
    assert 'bulk_corrections' in codes and 'dominant_corrections' not in codes
    # A different log of the same size, or a symlinked journal, is never used.
    (journal / 'main/OUTGEN').write_text(log.replace('00:00:00', '00:00:01'))
    assert not inspect_model_convergence(model)['bulk']['available']
    (journal / 'main/OUTGEN').write_text(log)
    linked = model / '.cmfgen-runs/20260102T000000Z-bbbbbbbb'
    journal.rename(tmp_path / 'outside')
    linked.symlink_to(tmp_path / 'outside')
    assert not inspect_model_convergence(model)['bulk']['available']


def _journal(model, name, log, steps):
    import json
    journal = model / '.cmfgen-runs' / name
    (journal / 'main').mkdir(parents=True)
    (journal / 'main/OUTGEN').write_text(log)
    (journal / 'result.json').write_text(json.dumps({'structural_steps': {'steps': steps}}))


def _step(iteration, temperature, depth=1):
    return {'global_iteration': iteration, 'mode': 'variable T', 'temperature_percent': temperature,
            'temperature_depth': depth, 'electron_percent': 0.0, 'electron_depth': 1}


def test_recorded_steps_win_over_an_undone_array_with_the_same_printed_maxima(tmp_path):
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = _model(tmp_path)
    kept, undone = {2: [80.0, -50.0], NT: [1.0, 0.1]}, {2: [80.0, -50.0], NT: [40.0, 0.1]}
    log = _outgen([_record(6, kept)])
    (model / 'STEQ_VALS').write_text(_array(kept) + _array(undone))
    (model / 'OUTGEN').write_text(log)
    # Live pairing alone accepts the undone attempt's array.
    assert bc.bulk_steps(model, [_record(6, kept)], time.time() - 5)['steps'][0]['temperature_percent'] == 40.0
    _journal(model, '20260101T000000Z-aaaaaaaa', log, [_step(6, 1.0)])
    state = inspect_model_convergence(model)
    assert state['bulk']['journal'] == '20260101T000000Z-aaaaaaaa'
    card = next(c for c in state['cards'] if c.get('kind') == 'structural')
    assert 'ΔT 1%' in card['value']
    assert bc.recorded_steps({'steps': [{**_step(6, 1.0), 'array': 'not-a-digest'}]}) == [_step(6, 1.0)]


def test_live_pairing_that_agrees_with_the_journal_keeps_ion_detail(tmp_path):
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = _model(tmp_path)
    kept = {2: [80.0, -50.0], NT: [1.0, 0.1]}
    log = _outgen([_record(6, kept)])
    (model / 'STEQ_VALS').write_text(_array(kept))
    (model / 'OUTGEN').write_text(log)
    recorded = bc.bulk_steps(model, [_record(6, kept)], time.time() - 5)['steps']
    _journal(model, '20260101T000000Z-aaaaaaaa', log, recorded)
    state = inspect_model_convergence(model)
    assert state['bulk']['available'] and 'journal' not in state['bulk']
    assert 'dominant_corrections' in [check['code'] for check in state['quality']['checks']]


def test_equal_structural_maxima_from_another_array_do_not_keep_live_detail(tmp_path):
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = _model(tmp_path)
    # Same printed maxima and the same largest T and Ne changes, at other depths and in another level.
    kept, undone = {2: [80.0, -50.0], NT: [1.0, 0.1]}, {1: [80.0, -50.0], NT: [0.1, 1.0]}
    log = _outgen([_record(6, kept)])
    (model / 'STEQ_VALS').write_text(_array(kept))
    recorded = bc.bulk_steps(model, [_record(6, kept)], time.time() - 5)['steps']
    (model / 'STEQ_VALS').write_text(_array(kept) + _array(undone))
    (model / 'OUTGEN').write_text(log)
    bc._SOLUTIONS.clear()
    live = bc.bulk_steps(model, [_record(6, kept)], time.time() - 5)['steps']
    assert live[0]['temperature_percent'] == recorded[0]['temperature_percent']
    assert live[0]['temperature_depth'] != recorded[0]['temperature_depth']
    _journal(model, '20260101T000000Z-aaaaaaaa', log, recorded)
    state = inspect_model_convergence(model)
    assert state['bulk']['journal'] == '20260101T000000Z-aaaaaaaa'
    plot = next(p for p in state['plots'] if p['title'] == 'Temperature and electron-density corrections')
    assert plot['data'][0]['customdata'][0][0] == recorded[0]['temperature_depth']
    assert 'dominant_corrections' not in [check['code'] for check in state['quality']['checks']]


def test_array_identity_ignores_what_cmfgen_appends_after_it(tmp_path):
    model = _model(tmp_path)
    first = {NT: [0.5, -2.0]}
    (model / 'STEQ_VALS').write_text(_array(first))
    before = bc.bulk_steps(model, [_record(1, first)], time.time() - 5)['steps'][0]['array']
    with (model / 'STEQ_VALS').open('a') as stream:
        stream.write(' STEQ ARRAY\n\n    1**  -3.1774E-09  2.2211E-08\n    5 *   5.2E-09  3.8E-09\n')
        stream.write(_array({NT: [0.25, 0.1]}))
    steps = bc.bulk_steps(model, [_record(1, first), _record(2, {NT: [0.25, 0.1]})], time.time() - 5)['steps']
    assert steps[0]['array'] == before != steps[1]['array']


def test_overflowing_journal_numbers_are_rejected():
    big = {'global_iteration': 1, 'mode': 'variable T', 'temperature_percent': 10**500, 'temperature_depth': 1,
           'electron_percent': 1.0, 'electron_depth': 1}
    assert bc.recorded_steps({'steps': [big, _step(2, 1.0)]}) == [_step(2, 1.0)]


def test_journal_match_needs_the_whole_log_not_just_its_tail(tmp_path):
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = _model(tmp_path)
    kept = {NT: [1.0, 0.1]}
    (model / 'STEQ_VALS').write_text(_array({NT: [40.0, 0.1]}))  # Matches neither log's printed maxima.
    filler = ''.join(f'Identical trailing output line {n:05d}\n' for n in range(2600))  # ~90 KiB
    earlier = _outgen([_record(6, kept)]) + filler
    later = earlier.replace('01-Jan-2026', '02-Jan-2026')
    assert len(earlier) == len(later) and earlier[-65536:] == later[-65536:]
    _journal(model, '20260101T000000Z-aaaaaaaa', earlier, [_step(6, 1.0)])
    _journal(model, '20260102T000000Z-bbbbbbbb', later, [_step(6, 40.0)])  # Newer: searched first.
    (model / 'OUTGEN').write_text(earlier)
    state = inspect_model_convergence(model)
    assert state['bulk']['journal'] == '20260101T000000Z-aaaaaaaa'
    assert 'ΔT 1%' in next(c for c in state['cards'] if c.get('kind') == 'structural')['value']


def test_significant_correction_ignores_levels_below_the_share_threshold(tmp_path):
    model = _model(tmp_path)
    (model / 'POINT1').write_text('28-Feb-2004 !Format date\n2 2 1 -1000 T\n')
    (model / 'SCRTEMP').write_bytes(checkpoint_bytes(nd=ND, nt=NT))
    changes = {1: [40.0, 3.0], 2: [-60.0, 1.0], 3: [5.0, 1.0], NT: [0.2, 0.1], NT - 1: [90.0, 0.0]}
    (model / 'STEQ_VALS').write_text(_array(changes))
    bulk = bc.bulk_steps(model, [_record(2, changes)], time.time() - 5)
    # Every population is 1e7, so each HI level and the next ion hold a third of hydrogen;
    # Ne and T are reported separately and never count.
    found = bc.significant_correction(model, bulk)
    assert (found['ion'], found['level'], found['depth'], found['change_percent']) == ('HI', 2, 1, -60.0)
    assert found['share'] == pytest.approx(1 / 3)
    assert bc.significant_correction(model, bulk, share=0.5) is None
    # A checkpoint rewritten in place, same record and endpoint values, is recomputed:
    # hydrogen level 2 at depth 1 becomes a trace level.
    import struct
    data = bytearray(checkpoint_bytes(nd=ND, nt=NT))
    row = struct.pack('<5d', 1e7, 1e7, 1e7, 1e10, 1.0)
    at = data.rfind(row)
    data[at + 8:at + 16] = struct.pack('<d', 1e-20)
    (model / 'SCRTEMP').write_bytes(bytes(data))
    rewritten = bc.significant_correction(model, bulk)
    assert (rewritten['level'], rewritten['change_percent']) == (1, 40.0)
    # Repeated requests come from the cache, not a rescan of the solution array.
    (model / 'STEQ_VALS').write_text('')
    assert bc.significant_correction(model, bulk) == rewritten
    assert bc.significant_correction(model, {'available': True, 'steps': []}) is None


def _verdict_inputs():
    steps = [{'global_iteration': n, 'mode': 'variable T', 'temperature_percent': 0.001, 'temperature_depth': 1,
              'electron_percent': 0.002, 'electron_depth': 1} for n in (10, 11, 12)]
    records = [{'global_iteration': n, 'luminosity_generated': 0.9994, 'luminosity_target': 1.0} for n in (10, 11, 12)]
    return steps, records


def test_structural_verdict_requires_settled_t_ne_and_luminosity():
    from cmfgen_viewer.model.convergence import structural_verdict
    steps, records = _verdict_inputs()
    verdict = structural_verdict(steps, records, {}, 0.01)
    assert verdict['status'] == 'converged' and verdict['label'] == 'Structurally converged'
    assert 'held up by population corrections.' in verdict['native_note']
    assert structural_verdict(steps, records, {}, None) is None
    assert structural_verdict(steps[:2], records, {}, 0.01) is None
    cases = [
        (lambda s, r: s[1].update(mode='Lambda'), 'Lambda or fixed-T'),
        (lambda s, r: s[2].update(electron_percent=0.08), 'ΔNe 0.08% ≥ EPS_TERM'),
        (lambda s, r: r[2].update(luminosity_generated=1.03), 'more than 1% from 1'),
        (lambda s, r: r[0].update(luminosity_generated=0.996), 'drifts'),
    ]
    for change, reason in cases:
        steps, records = _verdict_inputs()
        change(steps, records)
        verdict = structural_verdict(steps, records, {}, 0.01)
        assert verdict['status'] == 'changing' and reason in verdict['detail'], reason
        assert 'native_note' not in verdict
    # Missing evidence is reported as such, not as a measured change.
    for missing in (3, 2):
        steps, records = _verdict_inputs()
        for record in records[:missing]:
            record.pop('luminosity_generated')
        verdict = structural_verdict(steps, records, {}, 0.01)
        assert verdict['status'] == 'incomplete' and verdict['label'] == 'Structural evidence incomplete'
        assert 'Cannot assess: L/L* is not recorded for all' in verdict['detail'] and 'native_note' not in verdict
    steps, records = _verdict_inputs()
    steps[2]['electron_percent'] = 0.08
    records[0].pop('luminosity_generated')
    assert structural_verdict(steps, records, {}, 0.01)['status'] == 'changing'
    # A newer completed solve whose array is not paired yet withholds the verdict.
    steps, records = _verdict_inputs()
    records.append({'global_iteration': 13, 'solver_maximum_change': 0.1,
                    'luminosity_generated': 1.03, 'luminosity_target': 1.0})
    pending = structural_verdict(steps, records, {}, 0.01)
    assert pending['status'] == 'incomplete' and 'iteration 13 is not available yet' in pending['detail']
    assert pending['detail'].startswith('Iterations 10–12:')
    steps, records = _verdict_inputs()
    settling = structural_verdict(steps, records, {9: 'Ng acceleration'}, 0.01)
    assert 'Ng acceleration after iteration 9' in settling['detail']
    assert structural_verdict(steps, records, {8: 'Ng acceleration'}, 0.01)['status'] == 'converged'
    # An Ng step advances the counter: solves 8, 10, 11, 12 with Ng after 8 are still settling.
    for record in records:
        record['solver_maximum_change'] = 0.1
    records.insert(0, {'global_iteration': 8, 'solver_maximum_change': 0.1})
    skipped = structural_verdict(steps, records, {8: 'Ng acceleration'}, 0.01)
    assert skipped['status'] == 'changing' and 'Ng acceleration after iteration 8' in skipped['detail']


def test_native_note_says_whether_trace_or_significant_levels_hold_up_eps_term():
    from cmfgen_viewer.model.convergence import structural_verdict
    steps, records = _verdict_inputs()
    trace = structural_verdict(steps, records, {}, 0.01, {'ion': 'ArIV', 'level': 2, 'depth': 54,
                                                           'change_percent': -0.004, 'share': 1e-3})
    assert 'trace-level population corrections' in trace['native_note'] and '0.004%' in trace['native_note']
    significant = structural_verdict(steps, records, {}, 0.01, {'ion': 'ArIV', 'level': 2, 'depth': 54,
                                                                 'change_percent': -0.0288, 'share': 1e-3})
    assert 'include non-trace levels (largest 0.0288%, ArIV level 2 at depth 54)' in significant['native_note']


def test_solution_transitions_mark_ng_steps_and_revisions():
    from cmfgen_viewer.model.convergence import solution_transitions
    text = ('Current great iteration count is 5\n NG Acceleration performed using NG_BAND=   1\n'
            'Current great iteration count is 7\n Too many bad NG accelerations - NG acceleration cancelled\n'
            'Current great iteration count is 8\n Adjusted R grid in ADJUST_R_GRID_V4\n'
            'Current great iteration count is 9\n Revised hydrostatic structure and output new RVSIG_COL file\n')
    assert solution_transitions(text) == {5: 'Ng acceleration', 8: 'R-grid revision', 9: 'hydrostatic revision'}


def test_page_shows_structural_verdict_and_note_in_the_native_alert(tmp_path):
    from cmfgen_viewer.web.app import create_app
    model = tmp_path / 'model'
    model.mkdir()
    _model(model)
    (model / 'VADAT').write_text('F [DO_HYDRO]\n0.01D0 [EPS_TERM]\n')
    # Distinct arrays: repeated maxima would leave the pairing ambiguous and withhold the steps.
    changes = [{NT: [0.001 * k, 0.0005], NT - 1: [0.002, 0.001 * k]} for k in (3, 2, 1)]
    text = _outgen([_record(n, c) for n, c in zip((10, 11, 12), changes)])
    for n in (10, 11, 12):
        text += f'Luminosity of star (d=1,ND)(iteration {n}) is: 9.994E+05 1.0E+06\n'
    (model / 'OUTGEN').write_text(text)
    (model / 'STEQ_VALS').write_text(''.join(_array(c) for c in changes))
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key='test')
    page = app.test_client().get('/model-actions/main-computation/model')
    assert page.status_code == 200
    assert b'data-structural-verdict="converged"' in page.data and b'Structurally converged' in page.data
    # Iteration 13 completes (L/L* 1.03) before its solution array is written: no stale green badge.
    extra = {NT: [0.0004, 0.0002], NT - 1: [0.0007, 0.0003]}
    iteration_13 = _outgen([_record(13, extra)]).split('\n', 1)[1]  # Without a second run header.
    (model / 'OUTGEN').write_text(text + iteration_13
                                  + 'Luminosity of star (d=1,ND)(iteration 13) is: 1.03E+06 1.0E+06\n')
    page = app.test_client().get('/model-actions/main-computation/model')
    assert b'data-structural-verdict="incomplete"' in page.data and b'iteration 13 is not available yet' in page.data
    macro = app.jinja_env.get_template('_main_recommendations.html').module.main_convergence
    report = {'convergence': {'status': 'not_converged', 'label': 'Numerical convergence not reached', 'detail': 'd'}}
    note = {'status': 'converged', 'native_note': 'Structure is converged (see Structural convergence); x'}
    assert 'data-structural-note' in str(macro(report, structural=note))
    assert 'data-structural-note' not in str(macro(report))
    for status in ('converged', 'candidate'):  # A candidate's tolerance checks passed.
        report['convergence']['status'] = status
        assert 'data-structural-note' not in str(macro(report, structural=note))
