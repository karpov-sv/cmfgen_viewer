import json
from pathlib import Path

import pytest

from cmfgen_viewer.runner import run as runner
from cmfgen_viewer.runner.preparation import build_preparation_plan
from test_model_workflow import _write_initializable_workspace_inputs


def test_preparation_plan_and_execution(tmp_path, capsys):
    model = _write_initializable_workspace_inputs(tmp_path)
    before = (model / 'VADAT').read_bytes()
    assert runner.main([str(model), '--stage', 'prepare-lte', '--plan', '--json']) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['ready'] and plan['hydro_alignment']['ready']
    assert plan['hydro_alignment']['values']['TEFF'] == '2.5'
    assert not (model / 'lte').exists() and not (model / '.cmfgen-runs').exists()
    events = []
    result = runner.run_plan(plan, events.append)
    assert result['status'] == 'succeeded'
    assert result['preparation']['hydro_initialized']
    assert (model / 'VADAT').read_bytes() == before
    assert (model / 'RVSIG_COL_OLD').read_bytes() == (model / 'RVSIG_COL').read_bytes()
    assert '2.5 [TEFF]' in (model / 'lte/HYDRO_PARAMS').read_text()
    assert json.loads((Path(result['journal']) / 'result.json').read_text()) == result
    assert events[-1]['event'] == 'run_finished'
    assert not build_preparation_plan(model)['ready']


@pytest.mark.parametrize('changed', ['VADAT', 'template'])
def test_preparation_rejects_changed_sources(tmp_path, changed):
    model = _write_initializable_workspace_inputs(tmp_path)
    plan = build_preparation_plan(model)
    source = model / 'VADAT' if changed == 'VADAT' else tmp_path / 'templates/lte/HYDRO_PARAMS'
    source.write_text(source.read_text() + '! changed\n')
    result = runner.run_plan(plan)
    assert result['status'] == 'failed'
    assert 'changed since preflight' in result['passes'][0]['problems'][0]
    assert not (model / 'lte').exists()
    assert not (model / 'RVSIG_COL_OLD').exists()


def test_preparation_custom_templates_and_unsupported_inputs(tmp_path, capsys):
    model = _write_initializable_workspace_inputs(tmp_path)
    templates = tmp_path / 'custom-templates'
    (tmp_path / 'templates').rename(templates)
    hydro = templates / 'lte/HYDRO_PARAMS'
    hydro.write_text(hydro.read_text().replace('F [OLD_V]', 'T [OLD_V]'))
    assert runner.main([str(model), '--stage', 'prepare-lte', '--template-root', str(templates), '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    assert not result['preparation']['hydro_initialized']
    assert result['preparation']['hydro_initialization_issues']
    assert (model / 'lte/HYDRO_PARAMS').read_bytes() == hydro.read_bytes()


def test_preparation_sequence_rebuilds_lte_after_preparation(tmp_path, monkeypatch):
    model = _write_initializable_workspace_inputs(tmp_path)
    templates = tmp_path / 'templates'
    plan = runner.build_sequence_plan(model, ['prepare-lte', 'lte'], native_config={},
        configuration_sources={}, timeout=None, iterations=None, fresh_start=False,
        cleanup_files=None, template_root=templates)
    assert plan['initial_plan']['stage'] == 'prepare-lte'
    original = runner.run_plan

    def native_plan(model, *, stage, **kwargs):
        assert stage == 'lte' and (model / 'lte/HYDRO_PARAMS').is_file()
        return {'stage': stage, 'ready': True, 'errors': [], 'warnings': []}

    def execute(stage_plan, emit=None):
        if stage_plan['stage'] == 'lte':
            return {'stage': 'lte', 'status': 'succeeded', 'passes': []}
        return original(stage_plan, emit)

    monkeypatch.setattr(runner, 'build_run_plan', native_plan)
    monkeypatch.setattr(runner, 'run_plan', execute)
    result = original(plan)
    assert result['status'] == 'succeeded'
    assert result['completed_stages'] == ['prepare-lte', 'lte']


def test_template_option_requires_preparation_stage(tmp_path, capsys):
    assert runner.main([str(tmp_path), '--stage', 'cleanup', '--template-root', str(tmp_path)]) == 2
    assert '--template-root applies only to prepare-lte' in capsys.readouterr().err


def test_preparation_rejects_changed_template_selection(tmp_path):
    model = _write_initializable_workspace_inputs(tmp_path)
    plan = build_preparation_plan(model)
    (model / 'templates/lte').mkdir(parents=True)
    (model / 'templates/lte/GRID_PARAMS').write_text('new preferred template\n')
    result = runner.run_plan(plan)
    assert result['status'] == 'failed'
    assert 'Template selection changed' in result['passes'][0]['problems'][0]
    assert not (model / 'lte').exists()


def test_preparation_human_plan_and_packaged_fallback(tmp_path, capsys):
    model = _write_initializable_workspace_inputs(tmp_path)
    assert runner.main([str(model), '--stage', 'prepare-lte', '--plan', '--color', 'never']) == 0
    output = capsys.readouterr().out
    assert 'Initialize HYDRO_PARAMS from VADAT:' in output
    assert 'CON_R=' in output and 'Preparation preflight passed' in output
    (tmp_path / 'templates/lte/HYDRO_PARAMS').unlink()
    assert runner.main([str(model), '--stage', 'prepare-lte', '--plan', '--json']) == 0
    plan = json.loads(capsys.readouterr().out)
    assert plan['ready']
    hydro = next(item for item in plan['copies'] if Path(item['destination']).name == 'HYDRO_PARAMS')
    assert hydro['origin'] == 'packaged templates'
    assert not (model / 'lte').exists() and not (model / '.cmfgen-runs').exists()


def test_preparation_never_overwrites_partial_workspace(tmp_path):
    model = _write_initializable_workspace_inputs(tmp_path)
    (model / 'lte').mkdir()
    (model / 'lte/VADAT').write_text('keep existing inputs\n')
    plan = build_preparation_plan(model)
    assert not plan['ready'] and 'incomplete' in plan['errors'][0]
    assert (model / 'lte/VADAT').read_text() == 'keep existing inputs\n'


def test_preparation_and_journal_readable_under_restrictive_umask(tmp_path):
    import os

    model = _write_initializable_workspace_inputs(tmp_path)
    template = tmp_path / 'templates/lte/HYDRO_PARAMS'
    (model / 'VADAT').chmod(0o600)
    (model / 'MODEL_SPEC').chmod(0o600)
    template.chmod(0o600)
    plan = build_preparation_plan(model)
    old_mask = os.umask(0o077)
    try:
        result = runner.run_plan(plan)
    finally:
        os.umask(old_mask)
    assert result['status'] == 'succeeded'
    assert (model / 'lte').stat().st_mode & 0o777 == 0o755
    for name in ('VADAT', 'MODEL_SPEC', 'HYDRO_PARAMS'):
        assert (model / 'lte' / name).stat().st_mode & 0o777 == 0o644
    journal = Path(result['journal'])
    assert journal.stat().st_mode & 0o777 == 0o755
    assert journal.parent.stat().st_mode & 0o777 == 0o755
    for name in ('plan.json', 'result.json', 'events.jsonl'):
        assert (journal / name).stat().st_mode & 0o777 == 0o644
    assert template.stat().st_mode & 0o777 == 0o600
    assert (model / 'VADAT').stat().st_mode & 0o777 == 0o600


def _remove_teff_logg(model):
    vadat = model / 'VADAT'
    vadat.write_text(vadat.read_text().replace('2.5D0 [TEFF]\n', '').replace('3.7 [LOGG]\n', ''))


def test_preparation_warns_once_when_lte_will_refuse_vadat(tmp_path):
    model = _write_initializable_workspace_inputs(tmp_path)
    _remove_teff_logg(model)
    plan = build_preparation_plan(model)
    assert plan['ready']
    assert plan['lte_vadat_errors'] == ['Missing, duplicate, or invalid LTE [TEFF]',
                                        'Missing, duplicate, or invalid LTE [LOGG]']
    issues = plan['hydro_alignment']['issues']
    assert sum('[TEFF]' in issue for issue in issues) == 1
    assert sum(w.startswith('The lte stage will refuse') for w in plan['warnings']) == 1
    # CON_R ratio advice applies only when HYDRO_PARAMS is initialized from VADAT.
    assert not any('CON_R' in w for w in plan['warnings'])


def test_sequence_refuses_to_prepare_a_workspace_lte_would_reject(tmp_path, capsys):
    model = _write_initializable_workspace_inputs(tmp_path)
    _remove_teff_logg(model)
    assert runner.main([str(model), '--stage', 'prepare-lte', '--stage', 'lte', '--color', 'never',
                        '--cmfgen-root', str(tmp_path / 'cmfgen'), '--atomic-root', str(tmp_path / 'atomic')]) == 2
    err = capsys.readouterr().err
    assert 'lte (VADAT is copied unchanged): Missing, duplicate, or invalid LTE [TEFF]' in err
    assert 'Sequence cannot start — nothing launched' in err
    assert err.count('Recovery:') == 1
    assert not (model / 'lte').exists() and not (model / '.cmfgen-runs').exists()
