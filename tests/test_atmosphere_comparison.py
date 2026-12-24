"""Cross-model alignment, optional products and comparison routes."""
from pathlib import Path
import shutil
import subprocess

import numpy as np
import pytest

from cmfgen_viewer.spectra import atmosphere_comparison as comparison
from cmfgen_viewer.web.app import create_app


@pytest.fixture
def client(tmp_path):
    for name in ('a', 'b', 'c'):
        model = tmp_path / name
        model.mkdir()
        (model / 'MODEL_SPEC').write_text('model')
        (model / 'RVTJ').write_text('ND: 3\nRadius\n3 2 1\nTemperature\n1 2 3\nVelocity\n200 50 0\n')
    app = create_app(basepath=str(tmp_path), upload_root=str(tmp_path / 'uploads'))
    app.config['CMFGEN_VIEWER']['summary_cache_db'] = str(tmp_path / 'cache.sqlite')
    return app.test_client()


def test_selection(client):
    url = '/atmospheres/compare?model=a'
    assert b'id="model-1"' in client.get(url).data
    page = client.get(url + '&model=b&model=c')
    assert page.status_code == 200
    assert b'Additional profile overlays' in page.data
    assert b'id="pair-data"' in page.data
    assert b'Structural comparison remains available' in page.data
    assert b'id="pair-data"' not in client.get(url + '&model=../a').data
    assert client.get('/atmospheres/spectra?model=a&model=b&speed=0&centre=nan').status_code == 400


def test_wind_labels_and_fallback(client, tmp_path):
    (tmp_path / 'a' / 'VADAT').write_text('2D-8 [MDOT]\n1400 [VINF]\n')
    url = '/atmospheres/compare?model=a&model=b'
    html = client.get(url).get_data(as_text=True)
    assert 'Ṁ 2e-08 M☉/yr' in html and 'v∞ 1400 km/s' in html
    assert 'Missing Ṁ' in html
    (tmp_path / 'b' / 'VADAT').write_text('0 [MDOT]\n')
    html = client.get(url).get_data(as_text=True)
    assert 'Ṁ 0 M☉/yr' in html and 'Missing Ṁ' not in html


def test_full_page_selection(client):
    url = '/atmospheres/compare?model=b&model=a'
    expanded = client.get(url + '&expanded=1').data
    assert b'class="pair expanded"' in expanded
    assert b'Exit full page' in expanded
    assert b'name="expanded" value="1">' in expanded
    normal = client.get(url).data
    assert b'class="pair expanded"' not in normal
    assert b'name="expanded" value="1" disabled>' in normal


def spectrum(path, waves, flux):
    frequencies = ' '.join(str(2997.92458 / wave) for wave in waves)
    path.write_text(f'Continuum Frequencies ({len(waves)})\n{frequencies}\n'
                    'Observed intensity (Janskys)\n' + ' '.join(map(str, flux)) + '\n')


def test_shared_samples_and_normalization(client, tmp_path):
    for name, waves in [('a', [6400, 6500, 6600, 6700]), ('b', [6450, 6550, 6650])]:
        obs = tmp_path / name / 'obs'
        obs.mkdir()
        spectrum(obs / 'obs_fin_10', waves, [w - 6300 + (name == 'b') * 10 for w in waves])
        spectrum(obs / 'obs_cont', waves, [2] * len(waves))
    url = '/atmospheres/spectra?model=a&model=b&speed=0&centre=6550'
    data = client.get(url).get_json()
    assert data['x'] == pytest.approx([6450, 6500, 6550, 6600, 6650])
    assert data['curves'][2] == pytest.approx([5] * 5)
    assert 'formation' not in data
    spectrum(obs / 'obs_cont', waves, [2, 0, 2])
    assert client.get(url).status_code == 422
    (obs / 'obs_cont').unlink()
    assert client.get(url + '&mode=jy').get_json()['curves'][2] == pytest.approx([10] * 5)


def test_signed_flux_conservation():
    rows = np.array([[2, -3, 1], [4, 6, 0]])
    flux = comparison.rebin_shells([1, 2, 4], rows, [0, 1, 1.5, 3, 4, 5])
    np.testing.assert_allclose(flux, [[0, 1, 0, -1, 0], [0, 2, 5, 3, 0]])
    np.testing.assert_allclose(flux.sum(axis=1), rows.sum(axis=1))
    with pytest.raises(ValueError):
        comparison.rebin_shells([1, 2, 4], rows, [1, 3])


def test_maps_with_different_grids(monkeypatch):
    def contributions(model, revision, waves):
        radii = [1, 2, 6] if model == 'a' else [2, 3, 4, 5]
        return np.array(radii), np.ones((len(waves), len(radii))), [None] * len(waves)

    monkeypatch.setattr(comparison.flux_diagnostics, 'contributions_at', contributions)
    maps = comparison.formation_maps(['a', 'b'], ['1', '2'], (6500, 6600), [1, 1])
    for m, limits in zip(maps['maps'], [(1, 6), (2, 5)]):
        assert (maps['edges'][m['start']], maps['edges'][m['stop']]) == limits
        np.testing.assert_allclose(np.sum(m['share'], axis=1), 100)


@pytest.mark.skipif(not shutil.which('node'), reason='Node required for browser math')
def test_browser_math():
    subprocess.run(['node', str(Path(__file__).with_suffix('.cjs'))], check=True)
