"""Batch-restart matrix reuse and absence of progress far from convergence.

The shapes follow MN30_model1002: each 5-iteration batch restarts with a
reused BA (COMP_BA=F), then CMFGEN alternates fixed-T linearizations and
Lambda iterations because the changes stay above LAM_VAL.
"""
import pytest

from cmfgen_viewer.runner.auto import policies
from cmfgen_viewer.runner.auto.decisions import Context
from cmfgen_viewer.runner.auto.stall import no_progress, stale_restart_matrix


def _record(ba, lam, increase, decrease):
    return {'ba_computed': ba, 'lambda_iteration': lam, 'temperature_fixed': lam or ba is True,
            'maximum_increase_percent': increase, 'maximum_decrease_percent': decrease}


def _restart_batch(restart=1.23e4, fresh=510.0, lam=1630.0):
    return [_record(False, False, 183.0, restart), _record(True, True, 698.0, 99.2),
            _record(True, True, 391.0, 96.0), _record(True, False, fresh, 474.0),
            _record(True, True, lam, 97.2)]


def _context(model, batches, *, comp_ba='F', fix_ba='15.0D0'):
    (model / 'VADAT').write_text(f'{comp_ba} [COMP_BA]\n{fix_ba} [FIX_BA]\n')
    history, iteration = [], 0
    for rows in batches:
        records = []
        for row in rows:
            iteration += 1
            records.append({**row, 'global_iteration': iteration})
        history.append({'records': records, 'checkpoint': iteration,
                        'counts': {'nt': 10, 'nd': 50, 'totals': {}}})
    return Context(model, 'success', {}, {}, {}, history[-1], history, 'iterate', [], '')


def test_stale_restart_matrix_recomputes_ba_after_three_batches(tmp_path):
    decision = stale_restart_matrix(_context(tmp_path, [_restart_batch() for _ in range(3)]))
    assert decision.kind == 'action' and decision.action == 'restart_matrix'
    assert decision.changes == {'VADAT': {'COMP_BA': 'T'}}
    assert [o['restart_change_percent'] for o in decision.evidence['stale_restarts']] == [1.23e4] * 3
    assert decision.evidence['fix_ba_percent'] == 15.0


def test_stale_restart_matrix_accepts_fortran_false(tmp_path):
    assert stale_restart_matrix(_context(tmp_path, [_restart_batch()] * 3, comp_ba='.FALSE.'))


@pytest.mark.parametrize('case', [
    'recomputing', 'two_batches', 'lambda_larger', 'close_to_fresh', 'near_convergence',
    'restart_computed', 'restart_lambda', 'no_fresh_linearization', 'missing_change'])
def test_stale_restart_matrix_requires_the_full_signature(tmp_path, case):
    batches = [_restart_batch() for _ in range(3)]
    options = {}
    if case == 'recomputing':
        options['comp_ba'] = 'T'
    elif case == 'two_batches':
        batches = batches[:2]
    elif case == 'lambda_larger':
        batches[1] = _restart_batch(lam=2e4)
    elif case == 'close_to_fresh':
        batches[2] = _restart_batch(restart=900.0, fresh=510.0)
    elif case == 'near_convergence':
        batches = [[_record(False, False, 1.0, 9.0), _record(True, False, 4.0, 2.0)]] * 3
    elif case == 'restart_computed':
        batches[0][0] = _record(True, False, 183.0, 1.23e4)
    elif case == 'restart_lambda':
        batches[0][0] = _record(False, True, 183.0, 1.23e4)
    elif case == 'no_fresh_linearization':
        batches[1] = [row for row in batches[1] if row['lambda_iteration'] or row['ba_computed'] is False]
    elif case == 'missing_change':
        batches[2][3] = {**batches[2][3], 'maximum_increase_percent': None}
    assert stale_restart_matrix(_context(tmp_path, batches, **options)) is None


def _batches_with_medians(medians):
    # Five iterations per batch; the median is the middle value.
    return [[_record(True, i % 2 == 1, value * factor, 50.0) for i, factor in enumerate((40, .5, 1, .8, 3))]
            for value in medians]


def test_no_progress_stops_after_eight_batches_without_halving(tmp_path):
    medians = [426, 698, 1630, 2100, 1100, 1180, 345, 378]
    decision = no_progress(_context(tmp_path, _batches_with_medians(medians)))
    assert decision.kind == 'stop'
    assert 'No progress in 40 iterations' in decision.reason
    assert decision.evidence['batch_median_changes_percent'] == pytest.approx(medians)
    assert decision.evidence['checkpoints'] == list(range(5, 45, 5))


@pytest.mark.parametrize('medians', [
    [800, 900, 700, 850, 300, 250, 200, 150],   # the best later batch halved
    [400, 300, 250, 200, 150, 120, 99, 90],     # small corrections: stall policies apply
    [500, 600, 400, 700, 450, 500, 420],        # fewer than eight batches
])
def test_no_progress_leaves_improving_small_or_short_histories(tmp_path, medians):
    assert no_progress(_context(tmp_path, _batches_with_medians(medians))) is None


def test_no_progress_needs_complete_change_evidence(tmp_path):
    batches = _batches_with_medians([500] * 8)
    batches[3][2] = {**batches[3][2], 'maximum_decrease_percent': float('nan')}
    assert no_progress(_context(tmp_path, batches)) is None


def test_registry_orders_the_remedy_before_stall_checks_and_the_stop_last():
    ids = [policy['id'] for policy in policies.manifest()]
    assert ids.index('stale_restart_matrix') < ids.index('stalled_corrections')
    assert ids[-1] == 'no_progress'
    declared = {p.id: p for p in policies.POLICIES}
    assert declared['stale_restart_matrix'].max_applications == 1
    assert declared['no_progress'].when == declared['stale_restart_matrix'].when == 'success'


def _with_indicators(tmp_path, medians, steps=None, luminosity=None):
    """Batches whose medians stay high, with optional T-step and L/L* evidence per batch."""
    ctx = _context(tmp_path, _batches_with_medians(medians))
    for index, batch in enumerate(ctx.history):
        if steps is not None and steps[index] is not None:
            batch['raw_temperature_steps'] = [[-steps[index], 0.5 * steps[index], 0.0]]
        if luminosity is not None:
            batch['records'][-1].update(luminosity_generated=1.3e6 * luminosity[index], luminosity_target=1.3e6)
    return ctx


# MN30_model1002 run 8: trace-level medians stay at hundreds of percent while the
# temperature steps of the T-free full solves decay by ~0.7 per step and L/L* drifts.
RUN8_MEDIANS = [586, 457, 396, 420, 410, 405, 415, 400]
RUN8_STEPS = [2.6, 3.07, 2.68, 1.83, 1.39, 1.0, 0.8, 0.6]
RUN8_LUMINOSITY = [1.116, 1.122, 1.128, 1.13, 1.132, 1.133, 1.134, 1.135]


@pytest.mark.parametrize(('steps', 'luminosity'), [
    (RUN8_STEPS, RUN8_LUMINOSITY),                        # temperature converging
    ([0.9] * 8, RUN8_LUMINOSITY),                         # temperature settled
    ([2.5] * 8, [1.4, 1.38, 1.36, 1.34, 1.2, 1.15, 1.1, 1.05]),  # luminosity error halves
    ([2.5] * 8, [1.03, 1.03, 1.025, 1.02, 1.015, 1.015, 1.01, 1.01]),  # luminosity settled
])
def test_no_progress_continues_while_temperature_or_luminosity_improves(tmp_path, steps, luminosity):
    assert no_progress(_with_indicators(tmp_path, RUN8_MEDIANS, steps, luminosity)) is None


def test_no_progress_stops_when_no_indicator_improves(tmp_path):
    decision = no_progress(_with_indicators(tmp_path, RUN8_MEDIANS, [2.5] * 8, [1.5] * 8))
    assert decision.kind == 'stop'
    assert 'largest temperature step 2.5% -> 2.5%' in decision.reason
    assert 'luminosity error 50% -> 50%' in decision.reason
    assert decision.evidence['batch_temperature_steps_percent'] == [2.5] * 8
    assert decision.evidence['batch_luminosity_errors'] == pytest.approx([0.5] * 8)


def test_no_progress_ignores_an_indicator_missing_from_one_half(tmp_path):
    # Temperature held fixed in the earlier batches: only medians and luminosity can be compared.
    steps = [None] * 4 + [0.1] * 4
    decision = no_progress(_with_indicators(tmp_path, RUN8_MEDIANS, steps, [1.5] * 8))
    assert decision.kind == 'stop' and 'temperature step' not in decision.reason
