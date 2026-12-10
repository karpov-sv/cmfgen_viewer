"""Archive access, reviewed control recovery, and guarded housekeeping."""
import json
import re
from urllib.parse import urlencode

import pytest

from cmfgen_viewer.web.app import create_app
from cmfgen_viewer.model import activity as model_activity
from cmfgen_viewer.model.editor import load_model_parameter_file, save_model_parameter_edit
from cmfgen_viewer.model.history import (
    HistoryError,
    list_archives,
    archive_files,
    control_versions,
    load_archived_control,
    preview_housekeeping,
    apply_housekeeping,
    safe_path,
)
from cmfgen_viewer.model.recovery_files import RECOVERY_FILE_LIMIT
from test_model_editor import _write_model


@pytest.fixture
def model(tmp_path):
    root = tmp_path / 'model_a'
    _write_model(root)
    return root


@pytest.fixture
def journal(model):
    path = model / '.cmfgen-runs/20260101T120000Z-test'
    (path / 'inputs').mkdir(parents=True)
    (path / 'inputs/VADAT').write_text('0.5 [LSTAR]\nF [DO_HYDRO]\n')
    (path / 'plan.json').write_text(json.dumps({'stage': 'main', 'keep_large_files': True}))
    (path / 'result.json').write_text(json.dumps({'status': 'succeeded', 'finished_at': '2026-01-01T12:00:00+00:00'}))
    (path / 'ES_J_CONV').write_bytes(b'x' * (RECOVERY_FILE_LIMIT + 123))
    (path / 'process.log').write_bytes(b'HEAD\n' + b'x' * RECOVERY_FILE_LIMIT + b'\nTAIL')
    return path


def _app(model, writable=True):
    return create_app(basepath=str(model.parent), read_write_enabled=writable, secret_key='history-test')


def _token(response):
    return re.search(r'name="review_token" value="([^"]+)"', response.data.decode()).group(1)


def test_inventory_files_and_control_versions_include_runner_and_editor(model, journal):
    record = load_model_parameter_file(str(model.parent), model_relpath=model.name, file_relpath='VADAT')
    saved = save_model_parameter_edit(str(model.parent), model_relpath=model.name, file_relpath='VADAT', expected_digest=record['digest'], contents='2 [LSTAR]\n')
    entries, warnings = list_archives(model)
    assert not warnings
    assert {entry['kind'] for entry in entries} == {'Runner journal', 'Editor checkpoint'}
    assert next(entry for entry in entries if entry['kind'] == 'Runner journal')['policy'] == 'Full-size'
    versions = control_versions(model, 'VADAT')
    assert {entry['backup_relpath'] for entry in versions} == {saved['backup_relpath'], str(journal.relative_to(model) / 'inputs/VADAT')}
    entry, files = archive_files(model, str(journal.relative_to(model)))
    assert next(row for row in files if row['path'] == 'inputs/VADAT')['target'] == 'VADAT'
    archived = load_archived_control(model, entry['id'], entry['id'] + '/inputs/VADAT')
    assert '2 [LSTAR]' in archived['diff'] and '0.5 [LSTAR]' in archived['diff']
    assert (model / 'VADAT').read_text() == '2 [LSTAR]\n'


@pytest.mark.parametrize('relative', ['../outside', '/tmp/file', '.cmfgen-runs/../VADAT', 'lte/not-archives/file', 'VADAT'])
def test_archive_paths_are_model_scoped(model, relative):
    with pytest.raises(HistoryError):
        safe_path(model, relative)


def test_symlinks_are_not_followed_and_links_can_be_deleted_without_touching_targets(model, journal, tmp_path):
    external = tmp_path / 'external'
    external.mkdir()
    (external / 'secret').write_text('unchanged')
    (journal / 'linked-dir').symlink_to(external)
    (journal / 'linked-file').symlink_to(external / 'secret')
    _, files = archive_files(model, str(journal.relative_to(model)))
    assert any(row['kind'] == 'link' for row in files)
    assert not any(row['path'].endswith('/secret') for row in files)
    with pytest.raises(HistoryError, match='symlink'):
        safe_path(model, str(journal.relative_to(model) / 'linked-file'))
    review = preview_housekeeping(model, [str(journal.relative_to(model))], 'delete')
    apply_housekeeping(model, review)
    assert (external / 'secret').read_text() == 'unchanged'


def test_compaction_keeps_history_and_working_outputs(model, journal):
    (model / 'ES_J_CONV').write_text('working output')
    archive_id = str(journal.relative_to(model))
    review = preview_housekeeping(model, [archive_id], 'compact')
    assert review['reclaimable'] > RECOVERY_FILE_LIMIT
    assert (journal / 'ES_J_CONV').exists()
    assert not apply_housekeeping(model, review)
    assert not (journal / 'ES_J_CONV').exists()
    assert (journal / 'plan.json').is_file()
    assert (journal / 'process.log').stat().st_size == RECOVERY_FILE_LIMIT
    assert (model / 'ES_J_CONV').read_text() == 'working output'


@pytest.mark.parametrize('state', ['active', 'unknown'])
def test_housekeeping_blocks_active_or_unobservable_models(model, journal, monkeypatch, state):
    review = preview_housekeeping(model, [str(journal.relative_to(model))], 'delete')
    monkeypatch.setattr(model_activity, 'inspect_model_activity', lambda _: {'safe_to_modify': False, 'reason': state})
    with pytest.raises(HistoryError, match=state):
        apply_housekeeping(model, review)
    assert journal.exists()


def test_housekeeping_rejects_changed_archive_and_parent_selection(model, journal):
    review = preview_housekeeping(model, [str(journal.relative_to(model))], 'delete')
    (journal / 'new-file').write_text('new')
    with pytest.raises(HistoryError, match='changed'):
        apply_housekeeping(model, review)
    with pytest.raises(HistoryError, match='recognized'):
        preview_housekeeping(model, ['.cmfgen-runs'], 'delete')
    assert journal.exists()


def test_history_readonly_browse_and_signed_review(model, journal):
    client = _app(model).test_client()
    url = '/model-actions/history/' + model.name
    page = client.get(url + '?' + urlencode({'archive': str(journal.relative_to(model))}))
    assert page.status_code == 200
    assert b'Compare VADAT' in page.data and b'Download' in page.data
    preview = client.post(url, data={'archive_id': str(journal.relative_to(model)), 'cleanup_action': 'delete'})
    assert b'Confirm deletion' in preview.data
    assert journal.exists()
    invalid = client.post(url, data={'action': 'apply', 'review_token': 'forged'})
    assert b'invalid' in invalid.data and journal.exists()
    applied = client.post(url, data={'action': 'apply', 'review_token': _token(preview)})
    assert applied.status_code == 302 and not journal.exists()
    readonly = _app(model, False).test_client()
    assert readonly.get(url).status_code == 200
    assert readonly.post(url, data={'cleanup_action': 'delete'}).status_code == 403


def test_editor_always_shows_history_and_loads_runner_controls_for_review(model, journal):
    client = _app(model).test_client()
    url = '/model-actions/edit/' + model.name
    page = client.get(url + '?file=VADAT')
    assert b'Saved versions (1)' in page.data
    archived = str(journal.relative_to(model) / 'inputs/VADAT')
    loaded = client.get(url + '?' + urlencode({'file': 'VADAT', 'archived_file': archived}))
    assert b'Loaded checkpoint' in loaded.data
    assert b'Save Reviewed Changes' in loaded.data
    assert (model / 'VADAT').read_text().startswith('1.0')
    record = load_model_parameter_file(str(model.parent), model_relpath=model.name, file_relpath='VADAT')
    from cmfgen_viewer.model.editor import review_model_parameter_edit
    review = review_model_parameter_edit(str(model.parent), model_relpath=model.name, file_relpath='VADAT', expected_digest=record['digest'], contents='0.5 [LSTAR]\nF [DO_HYDRO]\n')
    response = client.post(url, data={'action': 'save', 'file_relpath': 'VADAT', 'expected_digest': record['digest'], 'contents': review['contents'], 'reviewed_digest': review['proposed_digest']})
    assert response.status_code == 302
    assert (model / 'VADAT').read_text().startswith('0.5')
    assert list((model / '.cmfgen-viewer-backups').glob('VADAT.*.bak'))
    empty = client.get(url + '?file=IN_ITS')
    assert b'Saved versions (0)' in empty.data and b'No saved versions for this file' in empty.data












def test_lte_editor_discovers_parent_workflow_snapshots(model):
    lte = model / 'lte'
    _write_model(lte)
    archive = model / '.cmfgen-viewer-backups/lte-hydro/20260101T120000Z'
    (archive / 'lte').mkdir(parents=True)
    (archive / 'lte/VADAT').write_text('0.5 [LSTAR]\nF [DO_HYDRO]\n')
    client = _app(model).test_client()
    url = '/model-actions/edit/' + model.name + '/lte'
    page = client.get(url + '?file=VADAT')
    assert b'Saved versions (1)' in page.data
    loaded = client.get(url + '?' + urlencode({'file': 'VADAT', 'archived_file': str(archive.relative_to(model) / 'lte/VADAT')}))
    assert loaded.status_code == 200
    assert b'Loaded checkpoint' in loaded.data and b'Save Reviewed Changes' in loaded.data
    assert (lte / 'VADAT').read_text().startswith('1.0')




def test_review_token_cannot_delete_another_models_archives(model, journal):
    other = model.parent / 'model_b'
    _write_model(other)
    client = _app(model).test_client()
    preview = client.post('/model-actions/history/' + model.name, data={'archive_id': str(journal.relative_to(model)), 'cleanup_action': 'delete'})
    response = client.post('/model-actions/history/' + other.name, data={'action': 'apply', 'review_token': _token(preview)})
    assert b'another model' in response.data
    assert journal.is_dir()


def test_compacted_archive_label_does_not_claim_full_recovery(model, journal):
    review = preview_housekeeping(model, [str(journal.relative_to(model))], 'compact')
    apply_housekeeping(model, review)
    entries, _ = list_archives(model)
    assert entries[0]['policy'] == 'Compacted'
    assert json.loads((journal / 'plan.json').read_text())['keep_large_files'] is True


def test_history_comparison_highlights_and_escapes_without_losing_navigation(model,journal):
    (model/'VADAT').write_text('1 [LSTAR]\n! current <script>alert(1)</script>')
    (journal/'inputs/VADAT').write_text('2 [LSTAR]\n! archived <script>alert(2)</script>')
    archive=journal.relative_to(model).as_posix()
    comparison=load_archived_control(model,archive,archive+'/inputs/VADAT')
    assert comparison['added']==2 and comparison['removed']==2
    assert [line['kind'] for line in comparison['diff_lines']][:3]==['header','header','range']
    assert '-! current' in comparison['diff'] and '\n+2 [LSTAR]' in comparison['diff']
    response=_app(model).test_client().get('/model-actions/history/'+model.name,
        query_string={'archive':archive,'file':archive+'/inputs/VADAT','older_than':5})
    text=response.get_data(as_text=True)
    assert response.status_code==200
    assert 'class="diff-added"' in text and 'class="diff-removed"' in text
    assert '&lt;script&gt;' in text and '<script>alert(' not in text
    assert 'older_than=5' in text
    assert 'id="history-compare-tab"' in text and 'aria-selected="true"' in text
    assert 'data-history-wrap' in text and 'data-history-changes' in text
    assert 'data-history-file-filter' in text


def test_history_diff_explains_line_ending_only_changes(model,journal):
    (model/'VADAT').write_bytes(b'1 [LSTAR]\r\n')
    (journal/'inputs/VADAT').write_bytes(b'1 [LSTAR]')
    archive=journal.relative_to(model).as_posix()
    comparison=load_archived_control(model,archive,archive+'/inputs/VADAT')
    assert comparison['diff_lines']==[] and comparison['line_endings_differ']
    page=_app(model).test_client().get('/model-actions/history/'+model.name,
        query_string={'archive':archive,'file':archive+'/inputs/VADAT'})
    assert b'Line endings or the final newline' in page.data
    assert b'This version matches' not in page.data


def test_history_cleanup_review_keeps_archive_and_filter_context(model,journal):
    archive=journal.relative_to(model).as_posix()
    page=_app(model).test_client().post('/model-actions/history/'+model.name,
        data={'archive':archive,'archive_id':archive,'older_than':'5','cleanup_action':'delete'})
    assert page.status_code==200
    assert b'Confirm deletion' in page.data
    assert b'id="archive-files"' in page.data
    assert b'name="older_than" value="5"' in page.data
    assert journal.exists()


def test_readonly_history_retains_comparison_controls_without_write_actions(model,journal):
    archive=journal.relative_to(model).as_posix()
    page=_app(model,False).test_client().get('/model-actions/history/'+model.name,
        query_string={'archive':archive,'file':archive+'/inputs/VADAT'})
    assert page.status_code==200
    assert b'data-history-wrap' in page.data and b'data-history-file-filter' in page.data
    assert b'Load into editor for review' not in page.data
    assert b'data-history-select-all' not in page.data
