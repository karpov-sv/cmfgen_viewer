"""Checks of the probe plans that automatic convergence asks the runner to execute.

A probe is a short main run with temporary control overrides. The runner applies
the overrides; the prerequisites each probe needs belong to automatic
convergence and live here.
"""

from .diagnostics import number
from .history import digest
from .hydro import enabled, structure_fixed
from .recovery import repaired_runtime
from ...model.checkpoint_state import RESTART_FILES

PROBES = ('hydro', 'population_recovery', 'global_ng', 'restart_history')


def _single_pass(stage, plan, iterations):
    return (stage == 'main' and len(plan['passes']) == 1 and
            str(plan['passes'][0]['overrides'].get('NUM_ITS')) == iterations)


def _continuation(plan):
    return plan.get('restart', {}).get('mode') == 'continuation'


def _hydro(model, plan, stage):
    seed = plan.get('hydro_seed_probe', False)
    seed_valid = (plan.get('restart', {}).get('mode') == 'fresh' and
        (plan.get('initialization') or {}).get('method') == 'POP' and
        number(model, 'HYDRO_DEFAULTS', 'N_ITS') == 1 and
        number(model, 'HYDRO_DEFAULTS', 'STRT_ITS') == 2 and
        number(model, 'HYDRO_DEFAULTS', 'ITS_DONE') == 0)
    if (not _single_pass(stage, plan, '1') or
            (not seed_valid if seed else not _continuation(plan)) or
            (seed and plan.get('hydro_recovery_probe')) or
            not enabled(model, 'DO_HYDRO') or not enabled(model, 'STOP_IF_MW', 'T')):
        return 'Invalid one-iteration hydro recovery probe'
    return None


def _population_recovery(model, plan, stage):
    if (not _single_pass(stage, plan, '3') or not _continuation(plan) or
            plan.get('initialization') or plan.get('hydro_recovery_probe') or
            not structure_fixed(model) or not repaired_runtime(plan)):
        return 'Invalid fixed-T Lambda population recovery probe'
    return None


def _global_ng(model, plan, stage):
    if (plan['global_ng_probe'] is not True or not _single_pass(stage, plan, '2') or
            not _continuation(plan) or
            plan.get('initialization') or plan.get('hydro_recovery_probe') or
            plan.get('population_recovery_probe') or
            enabled(model, 'FIX_T') or not structure_fixed(model) or
            not repaired_runtime(plan, minimum='2026-11-02.1')):
        return 'Invalid ordinary full-solve global Ng probe'
    return None


def _restart_history(model, plan, stage):
    if (plan['restart_history_probe'] is not True or not _single_pass(stage, plan, '1') or
            not _continuation(plan) or
            plan.get('initialization') or
            any(plan.get(k) for k in ('global_ng_probe', 'population_recovery_probe',
                                     'hydro_recovery_probe', 'hydro_seed_probe')) or
            any(enabled(model, k) for k in ('SN_MODEL', 'USE_FIXED_J', 'IMPURITY_CODE',
                                            'USE_J_REL', 'USE_DJDT_RTE')) or
            not structure_fixed(model) or not repaired_runtime(plan, minimum='2026-11-02.1')):
        return 'Invalid output-only restart-history probe'
    return None


_CHECKS = {'hydro': _hydro, 'population_recovery': _population_recovery,
           'global_ng': _global_ng, 'restart_history': _restart_history}


def probe_problem(model, plan, stage, probe):
    """Why the runner must refuse this probe plan, or None when it may run it."""
    return _CHECKS[probe](model, plan, stage)


def history_refresh_baseline(model):
    """Digests of the restart files that an output-only refresh must leave unchanged."""
    return {name: digest(model/name) for name in RESTART_FILES}
