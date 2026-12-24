import pytest

from cmfgen_viewer.parsers.atmosphere import atmosphere_profiles
from cmfgen_viewer.web.app import create_app


@pytest.fixture
def model(tmp_path):
    path = tmp_path / 'star'
    path.mkdir()
    (path / 'MODEL_SPEC').write_text('model')
    (path / 'RVTJ').write_text(
        'ND: 3\nRadius\n3 2 1\nTemperature\n1 2 3\nVelocity\n200 50 0\n'
        'Mass Density\n1D-12 1D-12 1D-12\nElectron density\n1D11 1D11 1D11\n'
        'Atom Density\n1D11 1D11 1D11\nClumping Factor\n1 1\n'
    )
    return path


def test_outward_profiles_and_markers(model):
    (model / 'MEANOPAC').write_text(' R I Tau(Ross)\n3 1 1D-1\n1 2 1D1\n')
    data = atmosphere_profiles(model)
    fields = data['fields']
    assert fields['depth'] == [3, 2, 1]
    assert fields['temperature'] == [30000, 20000, 10000]
    assert fields['tau'] == pytest.approx([10, 1, .1])
    assert 'clumping_factor' not in fields
    assert data['markers']['photosphere'] == pytest.approx(2.17609126)
    assert 1 < data['markers']['sonic'] < 2


@pytest.mark.parametrize('bad_grid', ['4 1 .1\n1 2 2', '3 1 0\n1 2 1', '3 1 ***\n1 2 1'])
def test_unusable_optical_depth(model, bad_grid):
    (model / 'MEANOPAC').write_text('R I Tau(Ross)\n' + bad_grid)
    data = atmosphere_profiles(model)
    assert 'tau' not in data['fields']
    assert 'photosphere' not in data['markers']


def test_read_only_atmosphere_routes(model):
    app = create_app(basepath=str(model.parent), upload_root=str(model.parent / 'uploads'))
    app.config['CMFGEN_VIEWER']['summary_cache_db'] = str(model.parent / 'summary.sqlite')
    client = app.test_client()
    assert b'href="/atmosphere/star"' in client.get('/view/star').data
    response = client.get('/atmosphere/star')
    assert response.status_code == 200
    assert b'id="atmosphere-data"' in response.data
    assert b'No compatible MEANOPAC' in response.data
    assert client.get('/atmosphere/../star').status_code == 404
    (model / 'RVTJ').write_text('Radius\n1 1\nTemperature\n1 2')
    assert b'complete RVTJ' in client.get('/atmosphere/star').data
    (model / 'RVTJ').unlink()
    assert client.get('/atmosphere/star').status_code == 404
