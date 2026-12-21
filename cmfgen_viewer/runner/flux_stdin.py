"""Read-only preparation and validation of the observer's sequential stdin."""

import math
from pathlib import Path

from ..formats.tokens import parse_float_token
from ..model.control_files import control_occurrences


def _number(value, key, *, zero=False):
    try:
        number = parse_float_token(value)
        valid = math.isfinite(number) and (number >= 0 if zero else number > 0)
    except (ValueError, TypeError, OverflowError):
        valid = False
    if not valid:
        raise ValueError(f"IN_FILE [{key}] requires one finite {'nonnegative' if zero else 'positive'} number")


def _model_mass(model):
    rows = control_occurrences((model / 'MODEL').read_text()).get('MASS', [])
    if len(rows) != 1:
        raise ValueError('MODEL requires exactly one [MASS] to prepare IN_FILE')
    value = rows[0]['value']
    _number(value, 'MASS')
    return value


def preview_flux_stdin(model: Path) -> dict:
    """Propose missing stdin without writing; preserve and validate existing input.

    Native CMF_FLUX reads RVTJ, MASS and ONLY_OBS_LINES sequentially. The
    runner validates the conventional parent atmosphere, so alternate paths
    and interactive (ask/scrat) modifiers cannot use that validation.
    """
    path = model / 'obs' / 'IN_FILE'
    if path.is_symlink():
        raise ValueError('IN_FILE must be a regular file, not a symlink')
    create = not path.exists()
    if create:
        text = f"../RVTJ [RVTJ]\n{_model_mass(model)} [MASS]\nF [ONLY_OBS_LINES]\n"
    else:
        if not path.is_file() or path.stat().st_size > 1024 * 1024:
            raise ValueError('IN_FILE must be a readable regular file smaller than 1 MiB')
        text = path.read_text()
    controls = control_occurrences(text)
    required = ('RVTJ', 'MASS', 'ONLY_OBS_LINES')
    for key in required:
        if len(controls.get(key, [])) != 1:
            raise ValueError(f'IN_FILE requires exactly one [{key}]')
    rows = sorted((row for group in controls.values() for row in group), key=lambda row: row['line'])
    active = [(i, line) for i, line in enumerate(text.splitlines(), 1)
              if line.strip() and not line.lstrip().startswith(('!', '#'))]
    if [row['line'] for row in rows] != [i for i, _ in active]:
        raise ValueError('IN_FILE contains an unrecognized input row; use value [KEY] format')
    if [row['key'] for row in rows[:3]] != list(required):
        raise ValueError('IN_FILE rows must start with [RVTJ], [MASS], [ONLY_OBS_LINES] in that order')
    for key, group in controls.items():
        if key not in (*required, 'SIG_GAU_KMS') or len(group) != 1:
            raise ValueError(f'IN_FILE contains unsupported or duplicate [{key}]')
    rvtj = controls['RVTJ'][0]['value']
    if (model / 'obs' / rvtj).resolve() != (model / 'RVTJ').resolve():
        raise ValueError('IN_FILE [RVTJ] must refer to the parent model RVTJ validated by the runner')
    mass = controls['MASS'][0]['value']
    _number(mass, 'MASS', zero=True)
    if parse_float_token(mass) == 0:
        _model_mass(model)  # Native zero means use the mass stored in MODEL.
    if controls['ONLY_OBS_LINES'][0]['value'].upper() not in {
        'T', 'F', '.TRUE.', '.FALSE.', '.T.', '.F.', 'OBS', 'UNOBS'
    }:
        raise ValueError('IN_FILE [ONLY_OBS_LINES] must be T, F, OBS, or UNOBS')
    if 'SIG_GAU_KMS' in controls:
        _number(controls['SIG_GAU_KMS'][0]['value'], 'SIG_GAU_KMS')
    return {'create': create, 'text': text, 'path': str(path)}
