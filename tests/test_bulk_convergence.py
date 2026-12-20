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
    misaligned = bc.bulk_steps(model, [_record(1, {NT: [1.0, 0.5]}, lam=True)], time.time() - 5)
    assert not misaligned['available'] and 'line up' in misaligned['reason']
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
    assert not any('history_key' in p for p in plots)  # Earlier-run history covers only OUTGEN plots.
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
