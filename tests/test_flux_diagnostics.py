"""Fine-grid flux diagnostics, native publication and read-only viewer access."""
import struct

import pytest
from werkzeug.datastructures import MultiDict

from cmfgen_viewer.runner.run import run_plan, build_sequence_plan, _sequence_stage_plan
from cmfgen_viewer.spectra.flux_diagnostics import available, sample
from cmfgen_viewer.web.app import create_app
from cmfgen_viewer.web.runner_job_views import parse_options
from test_runner import workspace, RVTJ_CORE

NATIVE = r"""
from pathlib import Path
import struct
control = Path('CMF_FLUX_PARAM').read_text()
def value(key):
    return next(row.split()[0] for row in control.splitlines() if '['+key+']' in row)
fine = value('VTURB_MIN') == '10.0D0' and value('GLOBAL_LINE') != 'SOB'
assert value('WR_IP') == value('WR_dFR') == ('T' if fine else 'F')
Path('OUT_FLUX').write_text('CMF_FLUX has finished')
Path('OBSFRAME').write_text('Continuum Frequencies (2)\n2 1\nObserved intensity (Janskys)\n3 4\n')
if not fine:
    Path('OBSFRAME').write_text(Path('OBSFRAME').read_text().replace('3 4','5 6'))
if fine:
    assert value('GLOBAL_LINE') == 'BLANK'
    assert value('NUM_ES') == '3'
    assert value('DO_SOB_LINES') == 'T'
    for name in ['IP_DATA', 'dFR_DATA']:
        assert not Path(name).exists()
        Path(name+'_INFO').write_text('2 24 8 1 4 T\n')
        rows = [(0,1,0),(1,0,0)] if name == 'IP_DATA' else [(2,1,0)]
        rows += [(1,2,2),(3,1,1)]
        Path(name).write_bytes(bytes(48)+struct.pack('<3i',5,2,2)+bytes(36)
                               +b''.join(struct.pack('<3d',*row) for row in rows))
    Path('PHOTOSPHERIC_RADIUS').write_text('test')
"""


@pytest.fixture
def fine(workspace):
    model, make_plan = workspace
    obs = model / 'obs'
    obs.mkdir()
    (model / 'RVTJ').write_text(RVTJ_CORE)
    (model / 'MODEL').write_text('50 [MASS]\n')
    (obs / 'IN_FILE').write_text('../RVTJ [RVTJ]\n1 [MASS]\nF [ONLY_OBS_LINES]\n')
    (obs / 'batobs.sh').write_text('ln -sf $atomic/test.dat OBS_ATOMIC\n')
    (obs / 'bat_ins.sh').write_text('# test\n')
    (obs / 'CMF_FLUX_PARAM_INIT').write_text(
        '1 [VTURB_FIX]\n1 [VTURB_MIN]\n1 [VTURB_MAX]\n3 [NUM_ES]\nT [DO_SOB_LINES]\n'
        'BLANK [GLOBAL_LINE]\nETAZ [INT_METH]\nF [WR_IP]\n')
    (obs / 'CMF_FLUX_PARAM').write_text('F [WR_IP]\n')
    (obs / 'IP_DATA').write_bytes(b'original')
    return model, make_plan


def test_publish_and_link_only_matching_spectrum(fine):
    model, make_plan = fine
    plan = make_plan(NATIVE, stage='flux', flux_diagnostics=True)
    assert plan['ready'], plan['errors']
    obs = model / 'obs'
    result = run_plan(plan)
    assert result['status'] == 'succeeded', result
    assert [step['id'] for step in result['passes']] == ['flux-15', 'flux-20', 'continuum', 'flux-10']
    assert (obs / 'IP_DATA').read_bytes() != b'original'
    assert (obs / 'dFR_DATA').is_file()
    assert (obs / 'PHOTOSPHERIC_RADIUS').is_file()
    assert not (obs / 'diagnostics_10').exists()
    assert not (obs / 'diagnostics.json').exists()
    assert (obs / 'OBSFRAME').read_bytes() == (obs / 'obs_fin_10').read_bytes()
    assert (obs / 'CMF_FLUX_PARAM').read_text() == 'F [WR_IP]\n'
    assert 'WR_dFR' not in (obs / 'CMF_FLUX_PARAM_INIT').read_text()
    assert sample(model, 1600)['contributions'] == [2, 1]
    assert sample(model, 2900)['intensity'] == [3, 1]
    app = create_app(basepath=str(model.parent), upload_root=str(model.parent / 'uploads'))
    client = app.test_client()
    endpoint = '/flux-diagnostics/model?wavelength='
    assert client.get(endpoint+'1550').json['flux'] == 3
    revision = available(model)['revision']
    assert client.get(endpoint+f'1550&revision={revision}').status_code == 200
    assert client.get(endpoint+'1550&revision=old').status_code == 404
    assert client.get(endpoint+'123').status_code == 404
    assert client.get(endpoint+'nan').status_code == 400
    for url in ('/atmosphere/model', '/spectrum/model?fin=obs_fin_10'):
        page = client.get(url).data
        assert b'id="flux-map"' in page
        assert page.count(b'id="scale"') == 1
        assert b'id="flux-shell"' in page
        assert b'id="flux-window" open' in page
        assert b'id="tab-formation" aria-selected="true"' in page
        assert b'id="tab-photosphere" aria-selected="false"' in page
        assert b'id="flux-view"' not in page
        assert b'radius_scale.js' in page
    assert b'id="flux-map"' not in client.get('/spectrum/model?fin=obs_fin_20').data
    (obs / 'obs_fin_10').write_text('new spectrum')
    assert not available(model)
    assert client.get(endpoint+'1550').status_code == 404


@pytest.mark.parametrize('bad', [
    "Path('IP_DATA').unlink()", "Path('dFR_DATA').write_bytes(bytes(30))",
    "Path('OBSFRAME').write_text(Path('OBSFRAME').read_text().replace('3 4','3 5'))",
    "Path('OBSFRAME').write_text(Path('OBSFRAME').read_text().replace('2 1','3 1'))",
])
def test_bad_files_stop_before_publication(fine, bad):
    model, make_plan = fine
    plan = make_plan(NATIVE+'    '+bad+'\n', stage='flux', flux_diagnostics=True)
    result = run_plan(plan)
    assert result['status'] == 'invalid_output', result
    assert 'Invalid flux diagnostics' in str(result['passes'][-1]['problems'])
    assert (model / 'obs/IP_DATA').read_bytes() == b'original'
    assert not (model / 'obs/obs_fin_10').exists()
    assert not (model / 'obs/dFR_DATA').exists()
    assert (model / 'obs/obs_cont').exists()


def test_option_and_sequence(fine):
    model, make_plan = fine
    original = make_plan(NATIVE, stage='flux')
    assert all('WR_DFR' not in step['overrides'] for step in original['passes'])
    seq = build_sequence_plan(model, ['flux', 'cleanup'],
        native_config={'cmfgen_root': model.parent/'cmf', 'atomic_root': model.parent/'atomic'},
        configuration_sources={}, timeout=None, iterations=None, fresh_start=False,
        cleanup_files=None, flux_diagnostics=True)
    assert _sequence_stage_plan(seq, 'flux', timeout=None)['passes'][-1]['diagnostics']
    for stages in ('main', 'main,flux', 'flux'):
        form = MultiDict({'stage_sequence': stages, 'flux_diagnostics': '1'})
        assert parse_options(form, [])['flux_diagnostics'] == ('flux' in stages)
    template = model / 'obs/CMF_FLUX_PARAM_INIT'
    template.write_text(template.read_text().replace('ETAZ','STAU'))
    assert not make_plan(NATIVE, stage='flux', flux_diagnostics=True)['ready']


def test_unsafe_targets_are_rejected(fine):
    model, make_plan = fine
    target = model / 'obs/dFR_DATA'
    target.symlink_to(model / 'obs/IP_DATA')
    plan = make_plan(NATIVE, stage='flux', flux_diagnostics=True)
    assert not plan['ready']
    assert any('Unsafe diagnostic output' in error for error in plan['errors'])
    assert target.read_bytes() == b'original'


@pytest.mark.parametrize('name', ['obs_fin', 'obs_fin_10', 'obs_fin_20'])
def test_manual_diagnostics_are_matched_by_content(fine, name):
    model, _ = fine
    obs = model / 'obs'
    spectrum = 'Continuum Frequencies (2)\n2 1\nObserved intensity (Janskys)\n3 4\n'
    (obs / 'obs_cont').write_text(spectrum)
    (obs / 'obs_fin_10').write_text(spectrum.replace('3 4', '2 6'))
    (obs / name).write_text(spectrum)
    for binary, grid in [('IP_DATA', [(0, 1, 0), (1, 0, 0)]), ('dFR_DATA', [(2, 1, 0)])]:
        (obs / (binary + '_INFO')).write_text('2 24 8 1 4 F\n')
        rows = grid + [(1, 2, 2), (3, 1, 1)]
        (obs / binary).write_bytes(bytes(48) + struct.pack('>3i', 5, 2, 2) + bytes(36)
                                  + b''.join(struct.pack('>3d', *row) for row in rows))
    before = set(obs.iterdir())
    info = available(model)
    assert info['spectrum'] == name
    assert sample(model, 1600, revision=info['revision'])['flux'] == 3
    client = create_app(basepath=str(model.parent), upload_root=str(model.parent/'uploads')).test_client()
    assert b'id="flux-map"' in client.get('/spectrum/model?fin=' + name).data
    assert ('fin=' + name).encode() in client.get('/atmosphere/model').data
    if name != 'obs_fin_10':
        assert b'id="flux-map"' not in client.get('/spectrum/model?fin=obs_fin_10').data
    assert before == set(obs.iterdir())
    (obs / 'IP_DATA').write_bytes(b'truncated')
    assert not available(model)
    assert client.get('/flux-diagnostics/model?wavelength=1600').status_code == 404


def test_wavelength_window_and_native_half_flux_radius(fine):
    model, _ = fine
    obs = model / 'obs'
    (obs / 'obs_fin').write_text('Continuum Frequencies (3)\n2 1.99 1.98\n'
                                 'Observed intensity (Janskys)\n4 5 4\n')
    for binary, grid in [('IP_DATA', [(0, 1, 0), (1, 0, 0)]), ('dFR_DATA', [(2, 1, 0)])]:
        (obs / (binary + '_INFO')).write_text('2 24 8 1 4 T\n')
        rows = grid + [(0, 4, 2), (1, 4, 1.99), (-1, 5, 1.98)]
        (obs / binary).write_bytes(bytes(48) + struct.pack('<3i', 5, 3, 2) + bytes(36)
                                  + b''.join(struct.pack('<3d', *row) for row in rows))
    client = create_app(basepath=str(model.parent), upload_root=str(model.parent/'uploads')).test_client()
    endpoint = '/flux-diagnostics/model?wavelength=1506&speed='
    data = client.get(endpoint+'3000').json
    assert data['native_count'] == 3
    assert data['flux'] == [4, 5, 4]
    assert data['shells'][1] == [4, 1]
    assert data['radii'][0] == pytest.approx([1.1, 1.5, 1.9])
    assert data['radii'][1] == sample(model, 1506)['radii']
    assert data['radii'][1][1] == pytest.approx(1.625)
    assert data['radii'][2] is None
    revision = available(model)['revision']
    pair = '/atmospheres/spectra?model=model&model=model&centre=1506&speed=3000&mode=jy'
    assert 'formation' not in client.get(pair + '&revision=stale&revision=stale').json
    aligned = client.get(pair + f'&revision={revision}&revision={revision}').json
    assert aligned['curves'][2] == [0, 0, 0]
    first, second = aligned['formation']['maps']
    assert first == second
    assert first['bounds'][0] == pytest.approx([1.1, 1.5, 1.9])
    assert first['bounds'][-1] is None
    assert all(sum(row) == pytest.approx(100) for row in first['share'])
    assert client.get(endpoint+'3000&revision=stale').status_code == 404
    assert client.get(endpoint+'1').status_code == 404
    for invalid in ['nan', '0', '-1', '30001', 'bad']:
        assert client.get(endpoint+invalid).status_code == 400
