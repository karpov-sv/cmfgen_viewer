"""Model-setup remedies learned from deepening legacy WR-derived models.

Each rule only inspects controls and evidence and returns a Decision; the
controller applies the narrowly validated change.
"""
from __future__ import annotations

import re
import shutil

from .decisions import Decision, Declined
from .diagnostics import control_value, number
from ...model.bulk_convergence import TRACE_FRACTION, bulk_steps, dominant_corrections, significant_extremes
from ...model.checkpoint_state import model_layout_against_spec
from ...model.convergence import parse_iteration_records, parse_run_started_epoch, run_segments
from ...model.initialization import inherited_grey_scaling_issue

# BAMAT holds NT*NT*NUM_BNDS*ND double-precision values; keep a margin for
# the retired one-band file and other outputs.
BAMAT_DISK_MARGIN = 1.5
TRIDIAGONAL_BANDS = 3
# solve_for_pops.f holds T where a population would fall by more than 80% or
# rise by more than 500% (at tau(es) < 1; deeper it allows 1000%/2000%).
FIX_T_DECREASE_PERCENT = -80.0
FIX_T_INCREASE_PERCENT = 500.0
PARTIAL_FIXED_T = re.compile(r"T will be held fixed over the following depths|Temperature held fixed at\s+\d+\s+depths")


def _flag(model, name, key, default):
    return control_value(model, name, key, default).upper().strip('.') in {'T', 'TRUE'}


def _model_variables(model):
    """NT from the MODEL header, only when its depths and ion/level layout match MODEL_SPEC.

    BAMAT scales as NT², so an NT from another atom set could badly
    underestimate the space needed; unknown compatibility gives None.
    """
    try:
        layout = model_layout_against_spec(model)
    except (OSError, UnicodeError):
        return None
    if not layout or layout['depths_match'] is not True or layout['ions_match'] is not True:
        return None
    return layout['variables']


def diagonal_solution(ctx):
    """A banded SOL_METH with NUM_BNDS=1 silently falls back to a diagonal solution.

    The populations stay valid, so the checkpoint can continue; only the BA
    matrix layout changes, so the one-band BAMAT is retired.
    """
    bands = number(ctx.model, 'MODEL_SPEC', 'NUM_BNDS')
    method = control_value(ctx.model, 'VADAT', 'SOL_METH', '').strip().upper()
    if bands != 1 or not method or method == 'DIAG':
        return None
    nd, nt = number(ctx.model, 'MODEL_SPEC', 'ND'), _model_variables(ctx.model)
    if not nd or not nt:
        raise Declined('Tridiagonal BA needs NT from a MODEL file matching the current depths and ion/level '
                       'layout to check disk space')
    estimate = nt * nt * TRIDIAGONAL_BANDS * nd * 8
    free = shutil.disk_usage(ctx.model).free
    if free < BAMAT_DISK_MARGIN * estimate:
        raise Declined(f'A tridiagonal BAMAT needs about {estimate / 1e9:.1f} GB; only {free / 1e9:.1f} GB is free')
    return Decision('action', f'VADAT [SOL_METH]={method} requests a banded solution but MODEL_SPEC [NUM_BNDS]=1 '
                    'makes CMFGEN fall back to a diagonal one, which cannot correct the deep temperature; '
                    'use a tridiagonal BA and retire the one-band matrix',
                    action='diagonal_solution', changes={'MODEL_SPEC': {'NUM_BNDS': str(TRIDIAGONAL_BANDS)}},
                    caches=('BAMAT', 'BAMATPNT'),
                    evidence={'nt': nt, 'nd': nd, 'bamat_bytes_estimate': estimate, 'free_bytes': free})


def inherited_grey_scaling(ctx):
    """A fresh start with IT_ON_T=T would scale its grey T by an unconverged source's T/T(grey)."""
    if (ctx.native_plan.get('restart') or {}).get('mode') != 'fresh':
        return None
    issue = inherited_grey_scaling_issue(ctx.model)
    if issue is None:
        return None
    if not (ctx.model / 'GREY_SCL_FAC_IN').is_file():
        raise Declined('Only GREY_SCL_FAC_IN is set aside automatically; review the older GREY_SCL_FAC')
    return Decision('action', 'Set GREY_SCL_FAC_IN aside so the fresh start uses unscaled grey temperatures at depth: '
                    + issue, action='inherited_grey_scaling', caches=('GREY_SCL_FAC_IN',),
                    evidence={'issue': issue})


def trace_temperature_freeze(ctx):
    """FIX_T_AUTO keeps T fixed although only trace levels are changing much.

    Large relative corrections of trace levels make CMFGEN hold T fixed over
    many depths, so no temperature-varying full step happens. Only then is
    automatic fixing turned off; it never touches FIX_T or Lambda iterations.
    """
    if len(ctx.history) < 3 or any(h.get('full_iterations') != 0 for h in ctx.history[-3:]):
        return None
    if not _flag(ctx.model, 'VADAT', 'FIX_T_AUTO', 'F') or _flag(ctx.model, 'VADAT', 'FIX_T', 'F'):
        return None
    records = (ctx.evidence or {}).get('records') or []
    if not any(r.get('temperature_fixed') and not r.get('lambda_iteration') for r in records):
        return None
    if not PARTIAL_FIXED_T.search(ctx.log or ''):
        return None
    runs = run_segments(ctx.log)
    started = parse_run_started_epoch(runs[-1][0]) if runs else None
    bulk = bulk_steps(ctx.model, parse_iteration_records(runs[-1][1] if runs else ctx.log), started)
    entries = dominant_corrections(ctx.model, bulk) if bulk.get('available') else []
    extremes = significant_extremes(ctx.model, bulk, share=TRACE_FRACTION) if bulk.get('available') else None
    if not entries or extremes is None or any(e['trace'] is None for e in entries):
        raise Declined('The levels behind the largest corrections could not be classified')
    def triggers(change):
        return change >= FIX_T_INCREASE_PERCENT or change <= FIX_T_DECREASE_PERCENT

    # Native fixing tests every solution variable, electron density and
    # temperature included.
    array = bulk.get('last_array') or {}
    structure = [*array.get('electrons', []), *array.get('temperature', [])]
    if not structure or any(triggers(change) for change in structure):
        return None
    # Every depth counts: one ion's largest correction can hide another of its levels.
    if any(entry and triggers(entry['change_percent']) for entry in extremes.values()):
        return None  # Non-trace populations change enough to justify automatic fixing.
    if not any(e['trace'] and triggers(e['change_percent']) for e in entries):
        return None  # No trace correction reaches the trigger either: the cause is unexplained.
    return Decision('action', 'FIX_T_AUTO keeps the temperature fixed although no non-trace level changes enough '
                    'to require it; only trace-ion corrections do. Let the temperature vary',
                    action='trace_temperature_freeze', changes={'VADAT': {'FIX_T_AUTO': 'F'}},
                    evidence={'dominant_corrections': entries, 'non_trace_extremes': extremes})
