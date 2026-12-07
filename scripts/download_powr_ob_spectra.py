#!/usr/bin/env python3
"""Download PoWR OB optical spectra one model at a time, with resumable files.

Uses the public individual-model form, not the site's whole-grid archive job.
By default fetches both normalized and calibrated optical spectra for OB-I.
Raw calibrated fluxes remain log10 F_lambda at 10 pc, as supplied by PoWR.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
from http.client import HTTPException
from io import BytesIO, StringIO
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlencode, urljoin, urlsplit
from urllib.request import Request, build_opener

import numpy as np


BASE_URL = "https://www.astro.physik.uni-potsdam.de/~wrh/PoWR/"
DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "data" / "powr_ob"
GRIDS = ("ob-i", "gal-ob-vd3", "lmc-ob-i", "lmc-ob-vd3", "smc-ob-i",
         "smc-ob-ii", "smc-ob-iii", "smc-ob-vd3", "subsmc-ob-vd3")
PRODUCTS = {"normalized": ("line", "linenorm"), "calibrated": ("line_calib", "lineflux")}
MODEL_RE = re.compile(r"\d{2}-\d{2}")
USER_AGENT = "cmfgen-viewer-powr-ob-downloader/1.0"


class ModelLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.models = set()

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag != "a" or "obmod" not in attrs.get("class", "").split():
            return
        model = parse_qs(urlsplit(attrs.get("href", "")).query).get("model", [""])[0]
        if MODEL_RE.fullmatch(model):
            self.models.add(model)


def discover_models(payload: bytes) -> list[str]:
    parser = ModelLinks()
    parser.feed(payload.decode("utf-8"))
    if not parser.models:
        raise ValueError("No available OB models found; the grid URL or website layout may have changed")
    return sorted(parser.models)


class OpticalRange(HTMLParser):
    def __init__(self):
        super().__init__()
        self.radios = {}
        self.labels = {}
        self.current_label = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "input" and attrs.get("name") == "wvlb":
            self.radios[attrs.get("id")] = attrs.get("value")
        if tag == "label":
            self.current_label = attrs.get("for")
            self.labels[self.current_label] = ""

    def handle_data(self, data):
        if self.current_label is not None:
            self.labels[self.current_label] += data

    def handle_endtag(self, tag):
        if tag == "label":
            self.current_label = None


def optical_settings(payload: bytes) -> dict[str, str]:
    parser = OpticalRange()
    parser.feed(payload.decode("utf-8"))
    for key, label in parser.labels.items():
        if re.search(r"\bVisual\b", label, re.I):
            bounds = re.search(r"([\d.]+)\s*[-–]\s*([\d.]+)", label)
            if (bounds and "air" in label.lower() and key in parser.radios
                    and 3000 < float(bounds[1]) < 3200 and 8900 < float(bounds[2]) < 10100):
                return {"wvlb": parser.radios[key], "start": bounds[1], "end": bounds[2]}
    raise ValueError("No recognized Visual/air optical band advertised by the model")


PARAMETERS = {
    "teff_k": r"TEFF\s*=\s*([\d.Ee+\-]+)",
    "log_g": r"LOG G_GRAV\s*=\s*([\d.Ee+\-]+)",
    "log_l_lsun": r"LOG L\s*=\s*([\d.Ee+\-]+)",
    "rstar_rsun": r"RSTAR\s*=\s*([\d.Ee+\-]+)",
    "log_mdot_msun_yr": r"M-DOT\s*=\s*([\d.Ee+\-]+)",
    "v_inf_km_s": r"VFINAL\s*=\s*([\d.Ee+\-]+)",
    "vdop_km_s": r"VDOP\s*=\s*([\d.Ee+\-]+)",
    "vturb_km_s": r"VTURB\s*=\s*([\d.Ee+\-]+)",
}


def validate_parameters(payload: bytes, model: str) -> dict:
    text = payload.decode("utf-8")
    if "<html" in text.lower() or "FUNDAMENTAL PARAMETERS" not in text:
        raise ValueError("Response is not a PoWR model parameter file")
    result = {}
    for key, pattern in PARAMETERS.items():
        match = re.search(pattern, text)
        if match is None or not math.isfinite(value := float(match[1])):
            raise ValueError(f"Missing or invalid model parameter: {key}")
        result[key] = value
    temperature, gravity = model.split("-")
    if (not np.isclose(result["teff_k"], int(temperature) * 1000, atol=1, rtol=0)
            or not np.isclose(result["log_g"], int(gravity) / 10, atol=.005, rtol=0)):
        raise ValueError(f"Parameter file does not describe model {model}")
    return result


def validate_spectrum(payload: bytes, product: str, settings: dict) -> dict:
    try:
        data = np.loadtxt(BytesIO(payload))
    except (ValueError, UnicodeError) as exc:
        raise ValueError("Response is not a two-column ASCII spectrum") from exc
    if (data.ndim != 2 or data.shape[1] != 2 or len(data) < 100
            or not np.isfinite(data).all() or np.any(np.diff(data[:, 0]) <= 0)):
        raise ValueError("Invalid, truncated, or unordered spectral samples")
    lo, hi = float(settings["start"]), float(settings["end"])
    if not (lo - 2 <= data[0, 0] <= lo + 2 and hi - 3 <= data[-1, 0] <= hi + 2):
        raise ValueError("Spectrum does not cover the requested optical band")
    if product == "normalized":
        if np.any(data[:, 1] < 0) or not np.any(data[:, 1] > 0):
            raise ValueError("Invalid normalized flux")
    else:
        with np.errstate(over="ignore", under="ignore"):
            flux = 10.0 ** data[:, 1]
        if not np.isfinite(flux).all() or np.any(flux <= 0):
            raise ValueError("Invalid calibrated log flux")
    return dict(points=len(data), wavelength_min_angstrom=float(data[0, 0]),
                wavelength_max_angstrom=float(data[-1, 0]), wavelength_convention="air",
                flux_convention="normalized" if product == "normalized" else "log10_flux_at_10pc")


def atomic_write(path: Path, payload: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class Client:
    """Sequential HTTP requests with pacing, bounded retries, and validation."""
    def __init__(self, *, delay=1.0, timeout=60, retries=3, opener=None, sleep=time.sleep):
        self.delay, self.timeout, self.retries = delay, timeout, retries
        self.opener = opener or build_opener()
        self.sleep = sleep
        self.previous_request = 0.0

    def fetch(self, endpoint: str, fields: dict, *, post=False, validate=lambda payload: None):
        encoded = urlencode(fields)
        url = urljoin(BASE_URL, endpoint)
        request = Request(url if post else f"{url}?{encoded}",
                          data=encoded.encode() if post else None,
                          headers={"User-Agent": USER_AGENT})
        for attempt in range(self.retries + 1):
            self.sleep(max(0, self.delay - (time.monotonic() - self.previous_request)))
            self.previous_request = time.monotonic()
            try:
                with self.opener.open(request, timeout=self.timeout) as response:
                    payload = response.read(32 * 1024 * 1024 + 1)
                    if len(payload) > 32 * 1024 * 1024:
                        raise ValueError("Unexpectedly large response")
                    advertised = response.headers.get("Content-Length")
                    if advertised is not None and len(payload) != int(advertised):
                        raise ValueError("Incomplete HTTP response")
                    validate(payload)
                    return payload
            except (OSError, ValueError, URLError, HTTPException) as exc:
                if attempt == self.retries:
                    raise
                wait = min(60, 2 ** (attempt + 1))
                if isinstance(exc, HTTPError):
                    retry_after = exc.headers.get("Retry-After", "")
                    if retry_after.isdigit():
                        wait = max(wait, int(retry_after))
                    if exc.code in {400, 401, 403, 404}:
                        raise
                print(f"  Retrying after {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
                self.sleep(wait)


def download_grid(client, output: Path, grid: str, *, products, models=None, limit=None, list_only=False):
    page = client.fetch("powrgrid2.php", {"grid": grid}, validate=discover_models)
    available = discover_models(page)
    if models and (missing := set(models) - set(available)):
        raise ValueError(f"Models not available in {grid}: {', '.join(sorted(missing))}")
    selected = [model for model in available if not models or model in models]
    if limit is not None:
        selected = selected[:limit]
    print(f"{grid}: {len(available)} available models; {len(selected)} selected", flush=True)
    if list_only:
        print("\n".join(selected))
        return 0
    root = output / grid
    manifest_path = root / "download_manifest.json"
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    if manifest and (manifest.get("grid") != grid or manifest.get("base_url") != BASE_URL):
        raise ValueError(f"Incompatible existing manifest: {manifest_path}")
    manifest.update(grid=grid, base_url=BASE_URL, available_models=available,
                    selected_models_last_run=selected, products_last_run=list(products))
    manifest.setdefault("files", {})
    manifest.setdefault("models", {})
    atomic_write(root / "grid.html", page)

    def save():
        manifest["updated_utc"] = datetime.now(timezone.utc).isoformat()
        atomic_write(manifest_path, (json.dumps(manifest, indent=2) + "\n").encode())
        if manifest["models"]:
            stream = StringIO()
            writer = csv.DictWriter(stream, fieldnames=["grid", "model", *PARAMETERS])
            writer.writeheader()
            for model, parameters in sorted(manifest["models"].items()):
                writer.writerow(dict(grid=grid, model=model, **parameters))
            atomic_write(root / "modelparameters.csv", stream.getvalue().encode())

    def obtain(relative, fields, validator, *, post=False):
        path = root / relative
        endpoint = "download.php"
        if path.is_file():
            payload = path.read_bytes()
            previous = manifest["files"].get(relative, {})
            try:
                info = validator(payload)
                if previous.get("sha256") and previous["sha256"] != hashlib.sha256(payload).hexdigest():
                    raise ValueError("Local checksum differs")
            except (ValueError, UnicodeError):
                print(f"  Replacing invalid local file: {relative}", flush=True)
            else:
                # Adopt validated files even if an interrupted run had not saved its manifest.
                manifest["files"][relative] = dict(sha256=hashlib.sha256(payload).hexdigest(),
                    url=urljoin(BASE_URL, endpoint), request_fields=fields, **info)
                return payload, False
        payload = client.fetch(endpoint, fields, post=post, validate=validator)
        info = validator(payload)
        atomic_write(path, payload)
        manifest["files"][relative] = dict(sha256=hashlib.sha256(payload).hexdigest(),
            url=urljoin(BASE_URL, endpoint), request_fields=fields, **info)
        save()
        return payload, True

    # Discover the site's actual Visual-band selector for each product.
    settings = {}
    for product in products:
        _, category = PRODUCTS[product]
        fields = dict(content="ranges", scat=category, grid=grid, model=selected[0])
        raw = client.fetch("ajax.php", fields, validate=optical_settings)
        settings[product] = optical_settings(raw)
        atomic_write(root / f"ranges_{product}.html", raw)
    failures = []
    downloaded = skipped = 0
    try:
        for index, model in enumerate(selected, 1):
            print(f"[{index}/{len(selected)}] {grid} {model}", flush=True)
            try:
                raw, fresh = obtain(f"parameters/{grid}_{model}.txt",
                    dict(content="modinfo", grid=grid, model=model),
                    lambda data: validate_parameters(data, model))
                manifest["models"][model] = validate_parameters(raw, model)
                downloaded += int(fresh)
                skipped += int(not fresh)
                save()
            except (OSError, ValueError, URLError, HTTPException) as exc:
                failures.append(dict(model=model, product="parameters", error=str(exc)))
                print(f"  FAILED parameters: {exc}", file=sys.stderr, flush=True)
                continue
            for product in products:
                datatype, _ = PRODUCTS[product]
                fields = dict(content="specdl", grid=grid, model=model, datatype=datatype,
                              dlformat="txt", **settings[product])
                try:
                    _, fresh = obtain(f"{product}/{grid}_{model}_{datatype}.txt", fields,
                        lambda data: validate_spectrum(data, product, settings[product]), post=True)
                    downloaded += int(fresh)
                    skipped += int(not fresh)
                except (OSError, ValueError, URLError, HTTPException) as exc:
                    failures.append(dict(model=model, product=product, error=str(exc)))
                    print(f"  FAILED {product}: {exc}", file=sys.stderr, flush=True)
    finally:
        manifest["failures_last_run"] = failures
        save()
    print(f"{grid}: {downloaded} files downloaded, {skipped} reused, {len(failures)} failures. Output: {root}", flush=True)
    return len(failures)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--grid", action="append", type=str.lower, choices=GRIDS,
                        help="Repeat for multiple grids; default: ob-i")
    parser.add_argument("--product", action="append", choices=PRODUCTS,
                        help="Default: both normalized and calibrated")
    parser.add_argument("--output-dir", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--model", action="append", help="Download only this model ID; repeatable")
    parser.add_argument("--limit", type=int, help="Download only the first N available models")
    parser.add_argument("--list-models", action="store_true", help="List available IDs without downloading files")
    parser.add_argument("--delay", type=float, default=1, help="Minimum seconds between requests (default: 1)")
    parser.add_argument("--timeout", type=float, default=60)
    parser.add_argument("--retries", type=int, default=3, help="Retries per failed file (default: 3)")
    args = parser.parse_args(argv)
    if (not math.isfinite(args.delay) or args.delay < 0 or not math.isfinite(args.timeout)
            or args.timeout <= 0 or args.retries < 0 or (args.limit is not None and args.limit < 1)):
        parser.error("Require finite delay >= 0, timeout > 0, retries >= 0, and limit >= 1")
    if args.model and any(not MODEL_RE.fullmatch(model) for model in args.model):
        parser.error("Model IDs must have the form 19-26")
    client = Client(delay=args.delay, timeout=args.timeout, retries=args.retries)
    failures = 0
    for grid in dict.fromkeys(args.grid or ["ob-i"]):
        try:
            failures += download_grid(client, args.output_dir.expanduser().resolve(), grid,
                products=list(dict.fromkeys(args.product or PRODUCTS)), models=args.model,
                limit=args.limit, list_only=args.list_models)
        except KeyboardInterrupt:
            print("Interrupted; rerun the same command to resume.", file=sys.stderr)
            return 130
        except (OSError, ValueError, URLError, HTTPException) as exc:
            print(f"{grid}: {exc}", file=sys.stderr)
            failures += 1
    return 2 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
