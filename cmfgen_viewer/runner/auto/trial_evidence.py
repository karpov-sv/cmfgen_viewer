"""Measurements shared by the provisional performance and Ng trials."""
import math

from ...formats.tokens import parse_float_token
from ...core.errors import RunnerError


def solver_change_metrics(evidence):
    values = [[r.get(k) for k in ('solver_maximum_change', 'maximum_increase_percent',
                                'maximum_decrease_percent')] for r in evidence['records']]
    if not values or not all(isinstance(v, (int, float)) and math.isfinite(v) and v >= 0
                             for row in values for v in row):
        raise RunnerError('Performance trial needs finite uncapped correction measurements')
    return [max(row) for row in values]


def thermal_steps_complete(evidence):
    rows = evidence.get('raw_temperature_steps', [])
    return len(rows) >= 2 and all(len(v) == evidence['counts']['nd'] and
        all(isinstance(x, (float, int)) and math.isfinite(x) for x in v) for v in rows)


def radiative_equilibrium_residual(model, nd):
    path = model/'OBSFLUX'
    if path.is_symlink() or not path.is_file() or path.stat().st_size > 32*1024**2:
        raise RunnerError('Missing/unsafe energy residual for bounded Ng')
    lines = path.read_text().splitlines()
    heads = [i for i, line in enumerate(lines)
             if line.strip().startswith('Departure from Rad Equilibrium Correction')]
    if not heads:
        raise RunnerError('Missing radiative-equilibrium energy residual')
    values = []
    for line in lines[heads[-1]+1:]:
        if not line.strip() and not values:
            continue
        row = [parse_float_token(token) for token in line.split()]
        if not row or any(v is None for v in row):
            break
        values.extend(row)
        if len(values) >= nd:
            break
    if len(values) != nd or not all(math.isfinite(v) for v in values):
        raise RunnerError('Incomplete radiative-equilibrium energy residual')
    energy = sum(abs(v) for v in values)
    if not math.isfinite(energy):
        raise RunnerError('Unrepresentable radiative-equilibrium energy residual')
    return energy


def has_full_iterations(evidence):
    rows = evidence.get('records', [])
    return (len(rows) >= 2 and evidence['full_iterations'] == evidence['iterations'] == len(rows)
            and not any(evidence.get(k) for k in ('hydro_revisions', 'ng_accelerations',
                        'checkpoint_updates', 'source_changed', 'population_cycle'))
            and all(r.get('ba_computed') is True and not r.get('temperature_fixed')
                    and not r.get('lambda_iteration') and
                    r.get('major_species_minimum_scale') == 1 for r in rows)
            and thermal_steps_complete(evidence)
            and len(evidence['raw_temperature_steps']) == len(rows)
            and max(abs(v) for row in evidence['raw_temperature_steps'] for v in row) <= .1)


def slow_thermal_tail(rows):
    """Require a large, nearly stationary flux error at an unchanged target."""
    targets, deviations = [], []
    for row in rows:
        generated, target = row.get('luminosity_generated'), row.get('luminosity_target')
        if (not all(isinstance(v, (int, float)) and math.isfinite(v) and v > 0
                    for v in (generated, target))):
            return False
        targets.append(target)
        deviations.append(generated/target-1)
    errors = [abs(v) for v in deviations]
    return (bool(errors) and min(errors) >= .02 and
            all(v*deviations[0] > 0 for v in deviations) and
            max(targets)/min(targets)-1 <= 1e-10 and
            .95 <= errors[-1]/errors[0] <= 1.01 and
            all(b <= 1.02*a for a, b in zip(errors, errors[1:])))
