"""Proposal to deepen a too optically thin analytic-velocity-law structure, and its guarded application."""
import math
from pathlib import Path
import re

import pytest

from cmfgen_viewer.model.deepening import deepening_proposal

VADAT = ('3            [VEL_LAW]\n0.4          [VCORE]            !Core\n50.0         [VPHOT]\n'
         'TRIDIAG      [SOL_METH]\nF            [IT_ON_T]\n')


def _model(root, *, tau=5.0, nd=40, law=3, bands=1):
    model = root / 'model'
    model.mkdir()
    (model / 'VADAT').write_text(VADAT.replace('3            [VEL_LAW]', f'{law}            [VEL_LAW]'))
    (model / 'MODEL_SPEC').write_text(f'{nd}          [ND]\n12          [NC]\n{nd + 12}          [NP]\n'
                                      f'{bands}           [NUM_BNDS]\n')
    (model / 'IN_ITS').write_text('10 [NUM_ITS]\n')
    # Logarithmic optical-depth grid from 1e-5 to the core value.
    rows = ''.join(f' {100 - d:.4f} {d + 1:3d} {10 ** (-5 + (5 + math.log10(tau)) * d / (nd - 1)):.4E}'
                   ' 1.0E-01 1.0 1.0 1.0\n' for d in range(nd))
    (model / 'MEANOPAC').write_text('   R   I   Tau(Ross)   /\\Tau ...\n' + rows)
    return model


def test_thin_core_gets_a_lower_vcore_more_depths_and_fresh_start_settings(tmp_path):
    proposal = deepening_proposal(_model(tmp_path))
    assert proposal['applicable']
    changes = proposal['changes']
    # (80/5)^(1/1.2) = 10.08: the tenfold drop that worked for model1623.
    assert changes['VADAT'] == {'VCORE': '0.04', 'IT_ON_T': 'T'}
    nd = int(changes['MODEL_SPEC']['ND'])
    assert 50 <= nd <= 80 and changes['MODEL_SPEC']['NP'] == str(nd + 12)
    assert changes['MODEL_SPEC']['NUM_BNDS'] == '3'
    assert {(r['file'], r['key'], r['current']) for r in proposal['rows']} >= {('VADAT', 'VCORE', '0.4'),
                                                                                ('MODEL_SPEC', 'ND', '40')}
    assert any('fresh start' in note for note in proposal['notes'])


@pytest.mark.parametrize('options,reason', [
    ({'tau': 60.0}, 'already 60'),
    ({'law': 7}, 'Only analytic velocity laws'),
])
def test_no_proposal_when_deep_enough_or_the_structure_is_not_set_by_vcore(tmp_path, options, reason):
    proposal = deepening_proposal(_model(tmp_path, **options))
    assert not proposal['applicable'] and reason in proposal['reason']


def test_meanopac_of_another_grid_is_not_used(tmp_path):
    model = _model(tmp_path)
    (model / 'MODEL_SPEC').write_text((model / 'MODEL_SPEC').read_text().replace('40          [ND]', '70          [ND]'))
    assert 'current depth grid' in deepening_proposal(model)['reason']


def test_very_thin_cores_are_deepened_in_bounded_steps(tmp_path):
    proposal = deepening_proposal(_model(tmp_path, tau=0.05))
    assert proposal['changes']['VADAT']['VCORE'] == '0.02'
    assert any('at most 20×' in note for note in proposal['notes'])


def test_banded_solution_and_grey_scaling_are_covered(tmp_path):
    model = _model(tmp_path, bands=3)
    (model / 'GREY_SCL_FAC_IN').write_text('!\n 2\n -1.0 1.4 0.4 1\n 0.5 1.17 2.0 2\n')
    proposal = deepening_proposal(model)
    assert 'NUM_BNDS' not in proposal['changes']['MODEL_SPEC']
    assert any('GREY_SCL_FAC_IN' in note for note in proposal['notes'])


def _client(tmp_path):
    from cmfgen_viewer.web.app import create_app
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key='deepen-tests')
    app.testing = True
    return app.test_client()


def _token(page):
    return re.search(r'name="review_token" value="([^"]*)"', page.get_data(as_text=True)).group(1)


def test_review_then_apply_writes_both_files_with_backups(tmp_path):
    model = _model(tmp_path)
    client = _client(tmp_path)
    page = client.get('/model-actions/deepen/model')
    assert page.status_code == 200 and b'data-deepen-changes' in page.data
    assert b'VCORE' in page.data and b'diff-added' in page.data
    assert (model / 'VADAT').read_text() == VADAT  # Review writes nothing.
    unconfirmed = client.post('/model-actions/deepen/model', data={'review_token': _token(page)})
    assert b'Confirm applying' in unconfirmed.data
    response = client.post('/model-actions/deepen/model', data={'review_token': _token(page), 'confirm_deepen': '1'})
    assert response.status_code == 302 and '/model-actions/main-computation/' in response.location
    assert '0.04 ' in (model / 'VADAT').read_text() and 'T            [IT_ON_T]' in (model / 'VADAT').read_text()
    assert re.search(r'^\d+\s+\[ND\]', (model / 'MODEL_SPEC').read_text(), re.M).group(0).split()[0] != '40'
    assert list(model.glob('.cmfgen-viewer-backups/**/VADAT*')) and list(model.glob('.cmfgen-viewer-backups/**/MODEL_SPEC*'))


def test_changes_after_review_require_a_new_review(tmp_path):
    model = _model(tmp_path)
    client = _client(tmp_path)
    token = _token(client.get('/model-actions/deepen/model'))
    (model / 'VADAT').write_text(VADAT.replace('50.0', '60.0'))
    response = client.post('/model-actions/deepen/model', data={'review_token': token, 'confirm_deepen': '1'})
    assert response.status_code == 200 and b'changed after review' in response.data
    assert '0.4 ' in (model / 'VADAT').read_text()


def test_unavailable_proposal_and_permissions(tmp_path):
    _model(tmp_path, tau=60.0)
    page = _client(tmp_path).get('/model-actions/deepen/model')
    assert b'data-deepen-unavailable' in page.data and b'review_token' not in page.data
    from cmfgen_viewer.web.app import create_app
    readonly = create_app(basepath=str(tmp_path), read_write_enabled=False, secret_key='deepen-tests')
    assert readonly.test_client().get('/model-actions/deepen/model').status_code == 403


def test_inner_boundary_finding_links_to_the_proposal(tmp_path):
    from cmfgen_viewer.web.app import create_app
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key='deepen-tests')
    finding = {'code': 'inner_optical_depth', 'title': 'Inner boundary optical depth is too small', 'severity': 'error',
               'message': 'm', 'path': 'OUTGEN', 'evidence': 'e', 'suggestions': ['s'], 'links': ['MEANOPAC']}
    runtime = {'workspace_available': True, 'kind': 'main',
               'diagnostics': [{'status': 'failed', 'phase_label': 'Main', 'status_label': 'Failed', 'summary': 'x',
                                'findings': [finding]}]}
    with app.test_request_context():
        template = app.jinja_env.get_template('_model_runtime_status.html')
        html = template.render(runtime=runtime, source_path='grid/model', runtime_source_path='grid/model')
        assert 'data-deepen-link' in html and '/model-actions/deepen/grid/model' in html
        other = template.render(runtime={**runtime, 'diagnostics': [{**runtime['diagnostics'][0],
                                'findings': [{**finding, 'code': 'inner_flux_accuracy'}]}]},
                                source_path='grid/model', runtime_source_path='grid/model')
        assert 'data-deepen-link' not in other


def test_rounded_vcore_keeps_integer_zeros(tmp_path):
    model = _model(tmp_path, tau=39.5)
    (model / 'VADAT').write_text(VADAT.replace('0.4          [VCORE]', '18           [VCORE]'))
    # (80/39.5)^(1/1.2) = 1.8, so VCORE 18 becomes 10, not 1.
    assert deepening_proposal(model)['changes']['VADAT']['VCORE'] == '10'


def _leftovers(model):
    return [path.name for path in model.iterdir() if path.name.startswith('.cmfgen-edit-')]


def test_persistent_write_failures_leave_both_files_unchanged(tmp_path, monkeypatch):
    from cmfgen_viewer.model import editor
    model = _model(tmp_path)
    original = {name: (model / name).read_text() for name in ('VADAT', 'MODEL_SPEC')}
    client = _client(tmp_path)
    token = _token(client.get('/model-actions/deepen/model'))
    mkstemp, calls = editor.tempfile.mkstemp, []

    def full_disk(*args, **kwargs):  # The first staged file fits; every later write fails.
        calls.append(kwargs.get('dir'))
        if len(calls) > 1:
            raise OSError(28, 'No space left on device')
        return mkstemp(*args, **kwargs)

    monkeypatch.setattr(editor.tempfile, 'mkstemp', full_disk)
    response = client.post('/model-actions/deepen/model', data={'review_token': token, 'confirm_deepen': '1'})
    assert response.status_code == 200 and b'every file was left unchanged' in response.data
    assert {name: (model / name).read_text() for name in original} == original
    assert _leftovers(model) == []
    monkeypatch.setattr(editor.tempfile, 'mkstemp', mkstemp)
    # The same review can then still be applied: no half-applied state proposes another VCORE step.
    response = client.post('/model-actions/deepen/model', data={'review_token': token, 'confirm_deepen': '1'})
    assert response.status_code == 302


def test_a_failed_install_is_undone_by_renames_alone(tmp_path, monkeypatch):
    from cmfgen_viewer.model import editor
    model = _model(tmp_path)
    original = {name: (model / name).read_text() for name in ('VADAT', 'MODEL_SPEC')}
    client = _client(tmp_path)
    token = _token(client.get('/model-actions/deepen/model'))
    replace = editor.os.replace

    def failing_install(source, destination):
        source, destination = Path(source), Path(destination)
        if destination.name == 'MODEL_SPEC' and not source.name.endswith('.original'):
            raise OSError('rename failed')
        replace(source, destination)

    def no_writes(*args, **kwargs):
        raise OSError(28, 'No space left on device')

    monkeypatch.setattr(editor.os, 'replace', failing_install)
    # Once both replacements are staged, nothing more may need to be written, even to undo.
    stage = editor.stage_replacement

    def stage_then_fill_disk(target, payload, *, mode):
        staged = stage(target, payload, mode=mode)
        if target.name == 'MODEL_SPEC':
            monkeypatch.setattr(editor.tempfile, 'mkstemp', no_writes)
        return staged

    monkeypatch.setattr(editor, 'stage_replacement', stage_then_fill_disk)
    response = client.post('/model-actions/deepen/model', data={'review_token': token, 'confirm_deepen': '1'})
    assert response.status_code == 200 and b'every file was left unchanged' in response.data
    assert {name: (model / name).read_text() for name in original} == original
    assert _leftovers(model) == []


def test_originals_that_cannot_be_restored_are_kept_and_reported(tmp_path, monkeypatch):
    from cmfgen_viewer.model import editor
    model = _model(tmp_path)
    original = {name: (model / name).read_text() for name in ('VADAT', 'MODEL_SPEC')}
    client = _client(tmp_path)
    token = _token(client.get('/model-actions/deepen/model'))
    replace = editor.os.replace

    def failing(source, destination):
        source, destination = Path(source), Path(destination)
        if destination.name == 'MODEL_SPEC':  # Neither the install nor the restoration of MODEL_SPEC works.
            raise OSError('rename failed')
        replace(source, destination)

    monkeypatch.setattr(editor.os, 'replace', failing)
    # MODEL_SPEC is moved aside (renamed away from its name) before its install fails.
    response = client.post('/model-actions/deepen/model', data={'review_token': token, 'confirm_deepen': '1'})
    text = response.get_data(as_text=True)
    assert response.status_code == 200 and 'restoring failed too' in text and 'MODEL_SPEC is kept at' in text
    assert (model / 'VADAT').read_text() == original['VADAT']  # The other file is still restored.
    kept = [path for path in model.iterdir() if path.name.endswith('.original')]
    assert len(kept) == 1 and kept[0].read_text() == original['MODEL_SPEC'] and str(kept[0]) in text
