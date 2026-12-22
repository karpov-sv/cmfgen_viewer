"""Model-setup remedies: diagonal fallback, inherited grey scaling, trace-ion temperature freeze."""
import struct
from collections import namedtuple

import pytest

from cmfgen_viewer.runner.auto import setup_remedies
from cmfgen_viewer.runner.auto.decisions import Context, Declined
from test_bulk_convergence import ND, NT, _array, _model, _outgen, _record
from test_checkpoint_health import checkpoint_bytes


def context(model, when='prepare', *, plan=None, evidence=None, history=(), log=''):
    return Context(model, when, plan or {}, {}, {}, evidence or {}, list(history), 'iterate', [], log)


def _diagonal_model(tmp_path, *, bands='1', method='TRIDIAG'):
    model = _model(tmp_path)
    (model / 'MODEL_SPEC').write_text(f'{ND} [ND]\n1 [NC]\n{ND + 1} [NP]\n{bands} [NUM_BNDS]\n2,2,30 [HI_ISF]\n')
    (model / 'VADAT').write_text('F [DO_HYDRO]\n' + (f'{method} [SOL_METH]\n' if method else ''))
    return model


def test_diagonal_fallback_is_replaced_by_a_tridiagonal_solution(tmp_path):
    model = _diagonal_model(tmp_path)
    decision = setup_remedies.diagonal_solution(context(model))
    assert decision.kind == 'action' and decision.changes == {'MODEL_SPEC': {'NUM_BNDS': '3'}}
    assert decision.caches == ('BAMAT', 'BAMATPNT')
    assert decision.evidence['bamat_bytes_estimate'] == NT * NT * 3 * ND * 8


@pytest.mark.parametrize('bands,method', [('3', 'TRIDIAG'), ('1', 'DIAG'), ('1', '')])
def test_intended_or_banded_solutions_are_left_alone(tmp_path, bands, method):
    assert setup_remedies.diagonal_solution(context(_diagonal_model(tmp_path, bands=bands, method=method))) is None


def test_tridiagonal_switch_needs_current_model_dimensions_and_disk(tmp_path, monkeypatch):
    model = _diagonal_model(tmp_path)
    current = (model / 'MODEL').read_text()
    (model / 'MODEL').write_text('5 !Number of depth points\n9 !Total number of variables\n\f')
    with pytest.raises(Declined, match='NT from a MODEL file'):
        setup_remedies.diagonal_solution(context(model))
    (model / 'MODEL').write_text(current)
    # BAMAT scales as NT², so an NT from another atom set is not trusted either.
    spec = (model / 'MODEL_SPEC').read_text()
    (model / 'MODEL_SPEC').write_text(spec.replace('2,2,30 [HI_ISF]', '3,3,30 [HI_ISF]'))
    with pytest.raises(Declined, match='ion/level'):
        setup_remedies.diagonal_solution(context(model))
    (model / 'MODEL_SPEC').write_text(spec)
    usage = namedtuple('usage', 'total used free')
    monkeypatch.setattr(setup_remedies.shutil, 'disk_usage', lambda path: usage(0, 0, 10))
    with pytest.raises(Declined, match='GB is free'):
        setup_remedies.diagonal_solution(context(model))


def _grey(model, ratio):
    (model / 'VADAT').write_text('F [DO_HYDRO]\nT [IT_ON_T]\n')
    (model / 'GREY_SCL_FAC_IN').write_text(f'!\n 2\n -1.0 1.4 0.4 1\n 0.5 {ratio} 2.0 2\n')


def test_inherited_grey_scaling_is_set_aside_only_for_fresh_starts(tmp_path):
    model = _model(tmp_path)
    _grey(model, 1.17)
    fresh = {'restart': {'mode': 'fresh'}}
    decision = setup_remedies.inherited_grey_scaling(context(model, plan=fresh))
    assert decision.kind == 'action' and decision.caches == ('GREY_SCL_FAC_IN',) and not decision.changes
    assert setup_remedies.inherited_grey_scaling(context(model, plan={'restart': {'mode': 'continuation'}})) is None
    _grey(model, 1.01)
    assert setup_remedies.inherited_grey_scaling(context(model, plan=fresh)) is None
    _grey(model, 1.17)
    (model / 'GREY_SCL_FAC_IN').rename(model / 'GREY_SCL_FAC')
    with pytest.raises(Declined, match='older GREY_SCL_FAC'):
        setup_remedies.inherited_grey_scaling(context(model, plan=fresh))


def _frozen_model(tmp_path, *, trace=True, fix_t='F', changes=None):
    model = _model(tmp_path)
    (model / 'VADAT').write_text(f'F [DO_HYDRO]\nT [FIX_T_AUTO]\n{fix_t} [FIX_T]\n')
    (model / 'POINT1').write_text('28-Feb-2004 !Format date\n2 2 1 -1000 T\n')
    data = bytearray(checkpoint_bytes(nd=ND, nt=NT))
    if trace:  # Hydrogen nearly all in its next ion at depth 1: HI is a trace ion there.
        row = struct.pack('<5d', 1e7, 1e7, 1e7, 1e10, 1.0)
        at = data.rfind(row)
        data[at:at + 16] = struct.pack('<2d', 1e-20, 1e-20)
    (model / 'SCRTEMP').write_bytes(bytes(data))
    changes = changes or {2: [-90.0, 0.0]}  # Enough to trigger native automatic fixing.
    (model / 'STEQ_VALS').write_text(_array(changes))
    log = _outgen([_record(2, changes, fixed=True)]) + ' T will be held fixed over the following depths  1 to  2\n'
    evidence = {'records': [{'global_iteration': 2, 'temperature_fixed': True, 'lambda_iteration': False}]}
    return model, evidence, log


def test_trace_ion_temperature_freeze_lets_the_temperature_vary(tmp_path):
    model, evidence, log = _frozen_model(tmp_path)
    history = [{'full_iterations': 0}] * 3
    decision = setup_remedies.trace_temperature_freeze(context(model, 'success', evidence=evidence,
                                                               history=history, log=log))
    assert decision.kind == 'action' and decision.changes == {'VADAT': {'FIX_T_AUTO': 'F'}}
    assert decision.evidence['dominant_corrections'][0]['trace'] is True
    # Fewer than three frozen batches, or a full step in them, is not yet a freeze.
    assert setup_remedies.trace_temperature_freeze(context(model, 'success', evidence=evidence,
                                                           history=history[:2], log=log)) is None
    assert setup_remedies.trace_temperature_freeze(context(
        model, 'success', evidence=evidence, history=[{'full_iterations': 0}] * 2 + [{'full_iterations': 1}],
        log=log)) is None
    # Without the native partial-fixing message the freeze is not FIX_T_AUTO's.
    assert setup_remedies.trace_temperature_freeze(context(model, 'success', evidence=evidence, history=history,
                                                           log=log.replace('T will be held fixed', 'x'))) is None


@pytest.mark.parametrize('trace,fix_t,changes', [
    (False, 'F', None),                            # The triggering correction is in a non-trace level.
    (True, 'T', None),                             # FIX_T holds T on purpose.
    (True, 'F', {2: [-90.0, -85.0]}),              # A trace correction at depth 1 hides a non-trace one at depth 2.
    (True, 'F', {2: [-90.0, 600.0]}),
    (True, 'F', {2: [-1.0, 0.0], NT - 1: [-90.0, 0.0]}),  # Electron density triggers it, not the trace level.
    (True, 'F', {2: [-90.0, 0.0], NT: [600.0, 0.0]}),     # So does temperature.
    (True, 'F', {2: [-50.0, 0.0]}),                       # Nothing reaches the trigger: unexplained freeze.
])
def test_freeze_is_kept_when_non_trace_levels_justify_it_or_t_is_fixed_on_purpose(tmp_path, trace, fix_t, changes):
    model, evidence, log = _frozen_model(tmp_path, trace=trace, fix_t=fix_t, changes=changes)
    assert setup_remedies.trace_temperature_freeze(context(
        model, 'success', evidence=evidence, history=[{'full_iterations': 0}] * 3, log=log)) is None


def test_non_trace_changes_below_the_native_trigger_do_not_justify_the_freeze(tmp_path):
    # HI at depth 2 is not trace and changes by +40%, below the 500% that makes CMFGEN fix T,
    # so the freeze comes from the trace correction at depth 1.
    model, evidence, log = _frozen_model(tmp_path, changes={2: [-90.0, 40.0]})
    decision = setup_remedies.trace_temperature_freeze(context(
        model, 'success', evidence=evidence, history=[{'full_iterations': 0}] * 3, log=log))
    assert decision.kind == 'action'
    assert decision.evidence['non_trace_extremes']['increase']['change_percent'] == 40.0
