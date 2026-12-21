from pathlib import Path

import pytest

from cmfgen_viewer.runner.flux_stdin import preview_flux_stdin
from cmfgen_viewer.runner.workflow_preflight import inspect_stage_preflight


VALID = '../RVTJ [RVTJ]\n30 [MASS]\nF [ONLY_OBS_LINES]\n'


@pytest.fixture
def model(tmp_path):
    (tmp_path / 'obs').mkdir()
    (tmp_path / 'MODEL').write_text('5.0D1 [MASS]\n')
    return tmp_path


def test_missing_input_is_proposed_from_completed_model_without_writes(model):
    (model / 'VADAT').write_text('99 [MASS]\n')
    proposal = preview_flux_stdin(model)
    assert proposal['create']
    assert proposal['text'] == VALID.replace('30', '5.0D1')
    assert not (model / 'obs' / 'IN_FILE').exists()
    report = inspect_stage_preflight(model, 'flux', activity={'safe_to_modify': True})
    assert any(i['code'] == 'flux-stdin-create' for i in report['issues'])
    assert not any(i['code'] == 'stage-input' and i['file'] == 'obs/IN_FILE' for i in report['issues'])
    assert not (model / 'obs' / 'IN_FILE').exists()


@pytest.mark.parametrize('mass', ['', 'NaN [MASS]\n', '-1 [MASS]\n', '1 [MASS]\n2 [MASS]\n'])
def test_generation_requires_unambiguous_finite_model_mass(model, mass):
    (model / 'MODEL').write_text(mass)
    with pytest.raises(ValueError, match='MASS'):
        preview_flux_stdin(model)


@pytest.mark.parametrize('mode', ['T', 'F', '.TRUE.', '.FALSE.', 'OBS', 'UNOBS'])
def test_existing_custom_values_are_preserved(model, mode):
    text = '! custom\n' + VALID.replace('F [ONLY_OBS_LINES]', f'{mode} [ONLY_OBS_LINES]') + '700 [SIG_GAU_KMS]\n'
    path = model / 'obs' / 'IN_FILE'
    path.write_text(text)
    before = path.stat()
    assert preview_flux_stdin(model) == {'create': False, 'text': text, 'path': str(path)}
    assert path.read_text() == text
    assert path.stat().st_mtime_ns == before.st_mtime_ns


@pytest.mark.parametrize('text, message', [
    ('', 'RVTJ'),
    (VALID + '31 [MASS]\n', 'MASS'),
    (VALID.replace('30 [MASS]\n', ''), 'MASS'),
    ('30 [MASS]\n../RVTJ [RVTJ]\nF [ONLY_OBS_LINES]\n', 'order'),
    (VALID.replace('../RVTJ', '../../other/RVTJ'), 'parent'),
    (VALID.replace('../RVTJ', '../RVTJ (ask)'), 'parent'),
    (VALID.replace('30', 'NaN'), 'MASS'),
    (VALID.replace('30', '-1'), 'MASS'),
    (VALID.replace('30', '1 2'), 'MASS'),
    (VALID.replace('F [ONLY', 'maybe [ONLY'), 'ONLY_OBS_LINES'),
    (VALID + 'NaN [SIG_GAU_KMS]\n', 'SIG_GAU_KMS'),
    (VALID + '1 [MASS_TYPO]\n', 'MASS_TYPO'),
    (VALID + 'unlabelled answer\n', 'unrecognized'),
])
def test_invalid_existing_input_blocks_without_rewriting(model, text, message):
    path = model / 'obs' / 'IN_FILE'
    path.write_text(text)
    with pytest.raises(ValueError, match=message):
        preview_flux_stdin(model)
    report = inspect_stage_preflight(model, 'flux', activity={'safe_to_modify': True})
    assert any(i['code'] == 'flux-stdin-invalid' for i in report['issues'])
    assert path.read_text() == text


def test_zero_mass_uses_native_model_mass(model):
    (model / 'obs' / 'IN_FILE').write_text(VALID.replace('30', '0'))
    assert not preview_flux_stdin(model)['create']
    (model / 'MODEL').write_text('NaN [MASS]\n')
    with pytest.raises(ValueError, match='MASS'):
        preview_flux_stdin(model)


@pytest.mark.parametrize('exists', [True, False])
def test_input_symlink_is_never_created_or_rewritten(model, exists):
    target = model / 'other'
    if exists:
        target.write_text(VALID)
    (model / 'obs' / 'IN_FILE').symlink_to(target)
    with pytest.raises(ValueError, match='symlink'):
        preview_flux_stdin(model)
    assert target.exists() == exists
