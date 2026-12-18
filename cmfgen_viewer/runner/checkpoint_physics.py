"""Conservative element/charge checks for recognized native checkpoint metadata.

Used by the large Lambda bootstrap, whose temporary MAX_LAM must not silently
lose element abundance. Unknown layouts or incomplete ion tables are refused.
"""
import os
import numpy as np

from ..model.checkpoint_health import WORDS_PER_RECORD, file_identity, read_words
from ..model.checkpoint_state import inspect_restart
from ..core.errors import RunnerError
from ..model.validation import rvtj_vector


ABUNDANCE_TOLERANCE = 1e-6


def checkpoint_physics(model):
    restart = inspect_restart(model)
    health = restart.get('binary_health', {})
    if restart['errors'] or health.get('status') != 'passed':
        raise RunnerError('Population recovery requires a recognized healthy binary checkpoint')
    nd, nt = health['nd'], health['nt']
    if nd*nt > 5_000_000:
        raise RunnerError('Checkpoint too large for automatic population-conservation verification')
    ions = []
    for line in (model/'MODEL').read_text().splitlines():
        row = line.split()
        if len(row) >= 12:
            try:
                ion = (int(row[8])-1, int(row[2]), float(row[3]), int(row[9]))
            except ValueError:
                continue
            # CMFGEN labels negative hydrogen H0. Its charge is stage - 1.
            if ion[2] == 0 and (row[0] != 'H0' or ion[0] != 0 or ion[1] != 1):
                raise RunnerError('Unknown stage-zero ion in MODEL')
            ions.append(ion)
    charge = np.zeros(nt-2)
    groups = {}
    covered = []
    for i, (start, count, stage, species) in enumerate(ions):
        if stage == 0 and (len(ions) < 2 or ions[1][2:] != (1, species)):
            raise RunnerError('Negative hydrogen requires a matching neutral hydrogen stage')
        ids = list(range(start, start+count))
        if i == len(ions)-1 or ions[i+1][3] != species:
            ids.append(start+count)
        if start < 0 or count < 1 or not 0 <= stage <= 100 or ids[-1] >= nt-2:
            raise RunnerError('Invalid ion metadata for population conservation')
        covered.extend(ids)
        charge[start:start+count] = stage-1
        if len(ids) > count:
            charge[ids[-1]] = stage
        groups.setdefault(species, []).extend(ids)
    if sorted(covered) != list(range(nt-2)):
        raise RunnerError('Incomplete or overlapping MODEL ion table for population conservation')
    pointer = restart['pointer']
    gr = (3*nd+WORDS_PER_RECORD-1)//WORDS_PER_RECORD
    pr = (nt*nd+WORDS_PER_RECORD-1)//WORDS_PER_RECORD
    start = max(2, gr)+(pointer['record']-1)*(pr+(gr if pointer['writes_rvsig'] else 0))
    order = '<' if health['byte_order'] == 'little' else '>'
    fd = os.open(model/'SCRTEMP', os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as stream:
        before = os.fstat(stream.fileno())
        geo = list(read_words(stream, start if pointer['writes_rvsig'] else 0, 3*nd, order))
        pops = np.fromiter(read_words(stream, start+(gr if pointer['writes_rvsig'] else 0), nd*nt, order), float).reshape(nd,nt)
        if file_identity(before) != file_identity(os.fstat(stream.fileno())) or file_identity(before) != file_identity((model/'SCRTEMP').lstat()):
            raise RunnerError('Checkpoint changed during conservation verification')
    error = float(np.max(np.abs(pops[:,:-2] @ charge / pops[:,-2]-1)))
    if not np.isfinite(pops).all() or np.any(pops <= 0) or not np.isfinite(error) or error > 1e-6:
        raise RunnerError('Population recovery checkpoint fails positivity or charge conservation')
    return {'geometry':geo, 'temperature':pops[:,-1].tolist(),
            'element_densities':{str(k):pops[:,ids].sum(axis=1).tolist() for k,ids in groups.items()},
            'charge_relative_error':error}


def compare_physics(before, after, *, fixed_temperature=False, abundance_tolerance=ABUNDANCE_TOLERANCE):
    if before['geometry'] != after['geometry'] or before['element_densities'].keys() != after['element_densities'].keys():
        raise RunnerError('Population recovery changed geometry or atomic setup')
    error = max(float(np.max(np.abs(np.array(after['element_densities'][k])/v-1)))
                for k,v in before['element_densities'].items())
    if not np.isfinite(error) or error > abundance_tolerance:
        raise RunnerError(f'Population recovery lost element abundance (maximum relative error {error:.6g})')
    if fixed_temperature and before['temperature'] != after['temperature']:
        raise RunnerError('Fixed-temperature population bootstrap changed temperature')
    return {'element_density_max_relative_change':error, 'charge_relative_error':after['charge_relative_error']}


def nominal_abundance_reference(model, baseline, electron_density):
    """Infer a fixed composition only when the matching RVTJ anchors clean layers.

    Native RVTJ Atom Density is POP_ATOM (the prescribed density), independent
    of the summed saved populations. MAJOR scaling can leave small departures
    from that composition even on a fixed grid.
    """
    path = model/'RVTJ'
    nd = len(electron_density)
    try:
        if path.is_symlink() or path.stat().st_size > 16 * 1024**2:
            return None
        text = path.read_text()
        vectors = {'Radius': baseline['geometry'][:nd],
                   'Velocity': baseline['geometry'][nd:2*nd],
                   'Temperature': baseline['temperature'],
                   'Electron density': electron_density}
        for heading, values in vectors.items():
            if not np.allclose(rvtj_vector(text, heading, nd), values, rtol=1e-7, atol=0):
                return None
        density = np.array(rvtj_vector(text, 'Atom Density', nd))
    except (OSError, ValueError):
        return None
    if np.any(density <= 0):
        return None
    keys = list(baseline['element_densities'])
    totals = np.array([baseline['element_densities'][key] for key in keys])
    fractions = np.median(totals/density, axis=1)
    if not np.isfinite(fractions).all() or np.any(fractions <= 0) or abs(fractions.sum()-1) > ABUNDANCE_TOLERANCE:
        return None
    nominal = fractions[:, None] * density
    errors = np.max(np.abs(totals/nominal-1), axis=0)
    deviating = np.flatnonzero(errors > ABUNDANCE_TOLERANCE)
    # Allow one discrepant layer on short grids and at most 10% otherwise.
    # This cannot justify a global density or abundance change.
    if nd < 3 or not 0 < len(deviating) <= max(1, nd//10) or float(errors.max()) > 1e-3:
        return None
    return {'source': 'RVTJ Atom Density and unaffected binary checkpoint layers',
            'element_densities': dict(zip(keys, nominal.tolist())),
            'starting_max_relative_error': float(errors.max()),
            'starting_deviating_depths': (deviating+1).tolist()}
