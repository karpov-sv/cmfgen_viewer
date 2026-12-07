from io import BytesIO
import json
from urllib.error import HTTPError, URLError

import numpy as np
import pytest

from scripts import download_powr_ob_spectra as downloader


GRID = b'''<a class="obmod" href="?grid=OB-I&amp;model=19-26#unten">model</a>
<a class="obmod" href="?grid=OB-I&amp;model=20-28#unten">model</a>
<a class="obmod" href="?grid=OB-I&amp;model=19-26#unten">duplicate</a>
<a href="?model=99-99">not an available OB model</a>'''
RANGES = b'''<input name="wvlb" id="uv" value="0"><label for="uv">UV 920 - 3100</label>
<input name="wvlb" id="vis" value="7"><label for="vis"><span>Visual</span>
(&lambda;<sub>air</sub> = 3099 - 9997 &#8491;)</label>'''
SETTINGS = dict(wvlb="7", start="3099", end="9997")


def parameters(model):
    t, g = model.split("-")
    return f'''* FUNDAMENTAL PARAMETERS
* TEFF = {int(t)*1000} K
* LOG G_GRAV = {int(g)/10} [CGS]
* LOG L = 5.29 L_SUN
* RSTAR = 40.865 R_SUN
* M-DOT = -7.000 DEX
* VFINAL = 585 KM/S
* VDOP = 30 KM/S
* VTURB = 7.07 KM/S
'''.encode()


def spectrum(product):
    wave = np.linspace(3099.1, 9996.878, 150)
    flux = np.ones(150) if product == "normalized" else -5 - np.log10(wave / wave[0])
    stream = BytesIO()
    np.savetxt(stream, np.column_stack((wave, flux)))
    return stream.getvalue()


class FakeClient:
    def __init__(self):
        self.calls = []
        self.failures = set()

    def fetch(self, endpoint, fields, *, post=False, validate=lambda value: None):
        self.calls.append((endpoint, fields.copy(), post))
        if (fields.get("model"), fields.get("datatype")) in self.failures:
            raise URLError("test failure")
        if endpoint == "powrgrid2.php":
            payload = GRID
        elif endpoint == "ajax.php":
            payload = RANGES
        elif fields["content"] == "modinfo":
            payload = parameters(fields["model"])
        else:
            assert post
            assert {key: fields[key] for key in SETTINGS} == SETTINGS
            assert fields["dlformat"] == "txt"
            payload = spectrum("normalized" if fields["datatype"] == "line" else "calibrated")
        validate(payload)
        return payload


def run(client, root, **kwargs):
    return downloader.download_grid(client, root, "ob-i", products=list(downloader.PRODUCTS), **kwargs)


def test_model_discovery_and_advertised_optical_selector():
    assert downloader.discover_models(GRID) == ["19-26", "20-28"]
    assert downloader.optical_settings(RANGES) == SETTINGS
    with pytest.raises(ValueError):
        downloader.discover_models(b"<html>Error</html>")
    with pytest.raises(ValueError):
        downloader.optical_settings(RANGES.replace(b"air", b"vac"))
    with pytest.raises(ValueError):
        downloader.validate_parameters(parameters("20-28"), "19-26")


def test_download_resume_checksums_and_corruption_repair(tmp_path):
    client = FakeClient()
    assert run(client, tmp_path) == 0
    root = tmp_path / "ob-i"
    manifest = json.loads((root / "download_manifest.json").read_text())
    assert len(manifest["files"]) == 6
    assert all(len(entry["sha256"]) == 64 for entry in manifest["files"].values())
    assert manifest["models"]["19-26"]["log_g"] == 2.6
    assert len((root / "modelparameters.csv").read_text().splitlines()) == 3
    stamps = {path: path.stat().st_mtime_ns for path in root.rglob("*.txt")}
    client.calls.clear()
    assert run(client, tmp_path) == 0
    assert all(path.stat().st_mtime_ns == stamp for path, stamp in stamps.items())
    assert not any(endpoint == "download.php" for endpoint, _, _ in client.calls)
    corrupt = root / "calibrated/ob-i_19-26_line_calib.txt"
    corrupt.write_bytes(b"server error")
    assert run(client, tmp_path) == 0
    assert corrupt.read_bytes() == spectrum("calibrated")
    # Even numerically valid local edits fail the recorded checksum.
    corrupt.write_bytes(spectrum("calibrated").replace(b"-5.000", b"-5.100", 1))
    assert run(client, tmp_path) == 0
    assert corrupt.read_bytes() == spectrum("calibrated")


def test_partial_failure_continues_and_rerun_downloads_only_missing_product(tmp_path):
    client = FakeClient()
    client.failures.add(("19-26", "line"))
    assert run(client, tmp_path) == 1
    root = tmp_path / "ob-i"
    assert not (root / "normalized/ob-i_19-26_line.txt").exists()
    assert (root / "normalized/ob-i_20-28_line.txt").is_file()
    assert len(json.loads((root / "download_manifest.json").read_text())["failures_last_run"]) == 1
    client.failures.clear()
    client.calls.clear()
    assert run(client, tmp_path) == 0
    calls = [(fields["model"], fields.get("datatype")) for endpoint, fields, _ in client.calls
             if endpoint == "download.php"]
    assert calls == [("19-26", "line")]
    assert not json.loads((root / "download_manifest.json").read_text())["failures_last_run"]


def test_list_only_subset_and_invalid_model_do_not_create_output(tmp_path):
    assert run(FakeClient(), tmp_path, list_only=True, limit=1) == 0
    assert not list(tmp_path.iterdir())
    with pytest.raises(ValueError, match="not available"):
        run(FakeClient(), tmp_path, models=["99-99"])
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize("problem", ["html", "truncated", "unordered", "nan", "columns"])
def test_bad_spectra_rejected(problem):
    data = np.loadtxt(BytesIO(spectrum("normalized")))
    if problem == "html":
        payload = b"<html>Service temporarily unavailable</html>"
    else:
        if problem == "truncated":
            data = data[:120]
        elif problem == "unordered":
            data[10, 0] = data[9, 0]
        elif problem == "nan":
            data[10, 1] = np.nan
        elif problem == "columns":
            data = data[:, :1]
        stream = BytesIO()
        np.savetxt(stream, data)
        payload = stream.getvalue()
    with pytest.raises(ValueError):
        downloader.validate_spectrum(payload, "normalized", SETTINGS)


def test_http_retry_validates_body_and_honors_retry_after():
    class Response(BytesIO):
        headers = {}

    class Opener:
        calls = 0

        def open(self, request, timeout):
            self.calls += 1
            if self.calls == 1:
                raise HTTPError(request.full_url, 429, "Slow down", {"Retry-After": "3"}, None)
            return Response(b"bad" if self.calls == 2 else GRID)

    sleeps = []
    opener = Opener()
    client = downloader.Client(delay=0, retries=2, opener=opener, sleep=sleeps.append)
    assert client.fetch("powrgrid2.php", {"grid": "ob-i"}, validate=downloader.discover_models) == GRID
    assert opener.calls == 3
    assert 3 in sleeps and 4 in sleeps
