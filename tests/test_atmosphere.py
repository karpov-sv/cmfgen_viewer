from pathlib import Path
import shutil
import subprocess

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
    assert b'id="atmos-expand"' in response.data
    assert b'No compatible MEANOPAC' in response.data
    assert client.get('/atmosphere/../star').status_code == 404
    (model / 'RVTJ').write_text('Radius\n1 1\nTemperature\n1 2')
    assert b'complete RVTJ' in client.get('/atmosphere/star').data
    (model / 'RVTJ').unlink()
    assert client.get('/atmosphere/star').status_code == 404


def test_ion_fractions_use_depth_order_and_only_terminal_ground(model):
    stamp = "Completion of Model: today\n"
    rvtj = model / 'RVTJ'
    rvtj.write_text(stamp + rvtj.read_text())
    pop = model / 'POPHE'
    data = (
        "Output format date: test\n" + stamp + "ND: 3\nHE/He abundance: 0.1\n"
        "10 10 10\nNumber of HeI levels: 2\nHeI Oscillator date: test\n"
        "1 2 3 2 1.0-120 0\n4 3 2\n"
        "Number of He2 levels: 1\nHe2 Oscillator date: test\n"
        "4 3 2\n3 2 8\n"
    )
    pop.write_text(data)
    ions = atmosphere_profiles(model)['ions']
    assert ions['He']['labels'] == ['He I', 'He II', 'He III']
    assert ions['He']['fractions'][0] == pytest.approx([1e-121, .5, .3])
    assert ions['He']['fractions'][1:] == [[.2, .3, .4], [.8, .2, .3]]
    client = create_app(basepath=str(model.parent), upload_root=str(model.parent/'uploads')).test_client()
    html = client.get('/atmosphere/star').data
    assert b'Ionization structure' in html and b'id="flux-map"' not in html
    for bad in [data[:-3], data.replace('today', 'yesterday'), data.replace('10 10', '11 10'),
                data.replace('4 3 2', '4 nan 2'), data.replace('ND: 3', 'ND: 2')]:
        pop.write_text(bad)
        assert not atmosphere_profiles(model)['ions']


def test_rvtj_only_ionization(model):
    rvtj = model / 'RVTJ'
    rvtj.write_text(rvtj.read_text() + (
        'Hydrogen Density\n10 10 10\nHelium Density\n1 1 1\n'
        'HI populations\n Number of Hydrogen levels: 1\nHI oscillator date: test\n'
        '1 2 3\n DHYD population\n9 8 7\n'
        ' He2 populations\n Number of Helium II levels: 1\nHe2 oscillator date: test\n'
        '.5 .4 .3\n DHe2 population\n.5 .6 .7\n'
    ))
    ions = atmosphere_profiles(model)['ions']
    assert ions['H']['labels'] == ['H I', 'H II']
    assert ions['H']['fractions'][1] == [.7, .8, .9]
    assert ions['He']['labels'] == ['He II', 'He III']
    assert ions['He']['fractions'][0] == [.3, .4, .5]


def test_wind_metadata_priority_and_zero_rate(model):
    (model / 'VADAT').write_text('2D-6 [MDOT]\n1400D0 [VINF]\n')
    profile = atmosphere_profiles(model)
    assert (profile['mdot'], profile['mdot_source']) == (2e-6, 'VADAT')
    assert (profile['vinf'], profile['vinf_source']) == (1400, 'VADAT')
    (model / 'MOD_SUM').write_text('Mdot=1.000E-08      Vinf1=2000.000\n')
    profile = atmosphere_profiles(model)
    assert (profile['mdot'], profile['mdot_source']) == (1e-8, 'MOD_SUM')
    assert (profile['vinf'], profile['vinf_source']) == (2000, 'MOD_SUM')
    path = model / 'RVTJ'
    path.write_text('Mdot(Msun/yr): 0.0D0\n' + path.read_text())
    profile = atmosphere_profiles(model)
    assert (profile['mdot'], profile['mdot_source']) == (0, 'RVTJ')


@pytest.mark.skipif(not shutil.which('node'), reason='Node required for wind rendering')
def test_wind_stream():
    subprocess.run(['node', str(Path(__file__).with_name('atmosphere_wind.cjs'))], check=True)


def test_photospheric_parameters(model):
    profile = atmosphere_profiles(model)
    assert profile['teff'] is None and profile['rphot'] is None
    summary = model / 'MOD_SUM'
    summary.write_text('L*=10000\nTau=6.667E-01   R /Rsun=4.5    Teff(K)=28000\n')
    profile = atmosphere_profiles(model)
    assert profile['teff'] == 28000
    assert profile['rphot'] == 4.5
    assert profile['luminosity'] == 10000
    assert profile['teff_source'] == 'MOD_SUM'
    # Never substitute the temperature at an arbitrary optical depth.
    summary.write_text('L*=10000\nTau=20   R /Rsun=4.5    Teff(K)=31000\n')
    assert atmosphere_profiles(model)['teff'] is None
    (model / 'MEANOPAC').write_text(' R I Tau(Ross)\n3 1 1D-1\n1 2 1D1\n')
    profile = atmosphere_profiles(model)
    assert profile['rphot'] == pytest.approx(2.17609126 / 6.957)
    assert profile['teff'] == pytest.approx(5772 * (10000 / profile['rphot']**2)**.25)
    assert profile['teff_source'] == 'L and Rphot'


@pytest.mark.skipif(not shutil.which('node'), reason='Node required for portrait colours')
def test_portrait_scales():
    subprocess.run(['node', str(Path(__file__).with_name('portrait.cjs'))], check=True)
