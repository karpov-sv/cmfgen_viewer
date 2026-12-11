#!/usr/bin/env python3
"""Import PoWR WR archives or individually downloaded OB optical pairs.

Calibrated columns are log10 F_lambda at 10 pc; normalized columns are
dimensionless. Only the known optical product is accepted, not arbitrary
PoWR SEDs or ultraviolet products. OB inputs use download_powr_ob_spectra.py's
manifest and original parameter files. --append adds models to an existing index.
"""

from __future__ import annotations

import argparse
import csv
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from cmfgen_viewer.spectra.grid_storage import STORAGE_FORMAT, write_compact_spectrum, load_spectrum
from cmfgen_viewer.spectra.wavelengths import air_to_vacuum, vacuum_to_air
from scripts.download_powr_ob_spectra import GRIDS as OB_GRIDS, validate_parameters, atomic_write


DEFAULT_OUTPUT = Path(__file__).resolve().parents[1] / "data" / "powr"
REFERENCE = "https://www.astro.physik.uni-potsdam.de/PoWR/"
PARAM_KEYS = ("teff_k", "r_trans_rsun", "mass_msun", "log_g", "log_l_lsun",
              "log_mdot_msun_yr", "v_inf_km_s", "r_23_rstar", "t_23_k")
FAMILIES = {"wne": "MW WNE", "wnl": "MW WNL-H20", "wc": "MW WC"}
OB_FAMILIES = {grid: grid.upper() for grid in OB_GRIDS}
OB_FAMILIES.update({"ob-i": "MW OB-I", "gal-ob-vd3": "MW GAL-OB-Vd3"})


def ob_pairs(source: Path, record, *, allow_incomplete=False, excluded=None) -> list[tuple]:
    """Use downloader provenance and raw parameters, rejecting incomplete grids."""
    pairs = []
    for path in sorted(source.rglob("download_manifest.json")):
        manifest = json.loads(path.read_text())
        family = manifest.get("grid")
        if family not in OB_FAMILIES:
            raise ValueError(f"Unsupported OB grid: {path}")
        models = manifest.get("available_models", [])
        downloaded_models = manifest.get("models", {})
        if (not models or len(models) != len(set(models))
                or not set(downloaded_models).issubset(models)
                or (not allow_incomplete and set(models) != set(downloaded_models))):
            raise ValueError(f"Incomplete OB download: {path}; rerun the downloader")
        record(path)
        for model in sorted(models):
            if not re.fullmatch(r"\d{2}-\d{2}", model):
                raise ValueError(f"Invalid OB model ID: {model}")
            relative = [f"parameters/{family}_{model}.txt",
                        f"normalized/{family}_{model}_line.txt",
                        f"calibrated/{family}_{model}_line_calib.txt"]
            files = [path.parent / name for name in relative]
            missing = model not in downloaded_models or any(
                not manifest.get("files", {}).get(name, {}).get("sha256") or not file.is_file()
                for name, file in zip(relative, files)
            )
            if missing and allow_incomplete:
                if excluded is not None:
                    errors = [item for item in manifest.get("failures_last_run", []) if item.get("model") == model]
                    excluded.append(dict(grid=family, model=model, source_manifest=str(path),
                                         reason="Incomplete download", download_errors=errors))
                continue
            for name, file in zip(relative, files):
                expected = manifest.get("files", {}).get(name, {}).get("sha256")
                if not expected or hashlib.sha256(file.read_bytes()).hexdigest() != expected:
                    raise ValueError(f"Missing or altered OB source: {file}; rerun the downloader")
            parameters = validate_parameters(files[0].read_bytes(), model)
            if parameters != manifest["models"][model]:
                raise ValueError(f"OB manifest parameters disagree with {files[0]}")
            record(files[0])
            # The OB parameter file supplies a derived microturbulence, not a
            # separately sampled grid dimension. Keep its non-integer precision.
            parameters["derived_vturb_km_s"] = parameters.pop("vturb_km_s")
            pairs.append((family, model, parameters, files[1], files[2]))
    return pairs


def read_parameters(path: Path, family: str) -> dict[str, dict]:
    text = path.read_text()
    if text.splitlines()[0].strip() != f"Parameter summary for Galactic Metallicity {FAMILIES[family]} grid":
        raise ValueError(f"Unsupported parameter table: {path}")
    rows = {}
    for line in text.splitlines():
        columns = line.split()
        if not columns or not re.fullmatch(r"\d{2}-\d{2}", columns[0]):
            continue
        if len(columns) != 10:
            raise ValueError(f"Malformed parameter row: {path}: {line}")
        values = np.asarray(columns[1:], dtype=float)
        if not np.isfinite(values).all() or columns[0] in rows:
            raise ValueError(f"Invalid or duplicate model parameters: {path}: {line}")
        rows[columns[0]] = dict(zip(PARAM_KEYS, values, strict=True))
    if not rows:
        raise ValueError(f"No model parameters: {path}")
    return rows


def read_pair(normalized: Path, calibrated: Path) -> dict[str, np.ndarray]:
    norm, calib = np.loadtxt(normalized), np.loadtxt(calibrated)
    for data, path in ((norm, normalized), (calib, calibrated)):
        if (data.ndim != 2 or data.shape[1] != 2 or data.shape[0] < 2
                or not np.isfinite(data).all() or np.any(np.diff(data[:, 0]) <= 0)):
            raise ValueError(f"Invalid spectrum: {path}")
        if data[0, 0] < 3098 or data[0, 0] > 3161 or data[-1, 0] < 8990 or data[-1, 0] > 10000:
            raise ValueError(f"Not the supported PoWR optical product: {path}")
    if np.any(norm[:, 1] < 0):
        raise ValueError(f"Negative normalized flux: {normalized}")
    with np.errstate(over="ignore", under="ignore"):
        flux = 10.0 ** calib[:, 1]
    if not np.isfinite(flux).all() or np.any(flux <= 0):
        raise ValueError(f"Invalid calibrated log flux: {calibrated}")
    vacuum = air_to_vacuum(calib[:, 0])
    arrays = {
        "wavelength_angstrom": vacuum,
        "flux_lambda_cgs": flux / vacuum_to_air(vacuum, flux_jacobian=True),
        "normalized_flux_candidate": norm[:, 1],
    }
    # Some published pairs have extra calibrated samples around line features.
    # Preserve both native axes rather than interpolating either product.
    if not np.array_equal(norm[:, 0], calib[:, 0]):
        arrays["normalized_wavelength_angstrom"] = air_to_vacuum(norm[:, 0])
    return arrays


def import_grid(source: Path, output: Path, *, log=print, append=False, allow_incomplete_ob=False) -> int:
    """Publish a complete new grid atomically, leaving source downloads untouched."""
    source, output = source.expanduser().resolve(), output.expanduser().resolve()
    if output.exists() and not append:
        raise FileExistsError(f"Output already exists: {output}; choose a new output directory")
    existing_rows = []
    existing_manifest = {}
    if output.exists():
        existing_manifest = json.loads((output / "manifest.json").read_text())
        if existing_manifest.get("grid") != "powr":
            raise ValueError("Can only append to an existing PoWR catalogue")
        with (output / "models.csv").open(newline="") as handle:
            existing_rows = list(csv.DictReader(handle))
        if {row["model_name"] for row in existing_rows} != {
            row["model_name"] for row in existing_manifest["models"]
        }:
            raise ValueError("Existing PoWR index and manifest disagree")
    pairs = []
    provenance = []

    def record(path):
        provenance.append({"path": str(path.relative_to(source)),
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})

    for family in FAMILIES:
        norm_dir = source / f"griddl-{family}-line"
        calib_dir = source / f"griddl-{family}-line_calib"
        if not norm_dir.exists() and not calib_dir.exists():
            continue
        tables = [directory / "modelparameters.txt" for directory in (norm_dir, calib_dir)]
        params, calibrated_params = (read_parameters(path, family) for path in tables)
        if params != calibrated_params:
            raise ValueError(f"Parameter tables differ for {family}")
        for path in tables:
            record(path)
        normalized = {path.name.removeprefix(f"{family}_").removesuffix("_line.txt"): path
                      for path in norm_dir.glob(f"{family}_*_line.txt")}
        calibrated = {path.name.removeprefix(f"{family}_").removesuffix("_line_calib.txt"): path
                      for path in calib_dir.glob(f"{family}_*_line_calib.txt")}
        if not normalized or normalized.keys() != calibrated.keys() or not normalized.keys() <= params.keys():
            raise ValueError(f"Missing spectra or parameters for {family}")
        for model in sorted(normalized):
            if not re.fullmatch(r"\d{2}-\d{2}", model):
                raise ValueError(f"Unrecognized model name: {model}")
            pairs.append((family, model, params[model], normalized[model], calibrated[model]))
    excluded = []
    pairs.extend(ob_pairs(source, record, allow_incomplete=allow_incomplete_ob, excluded=excluded))
    if not pairs:
        raise ValueError(f"No extracted PoWR optical grid pairs under {source}")
    names = [f"{family}_{model}" for family, model, *_ in pairs]
    if len(names) != len(set(names)) or set(names).intersection(row["model_name"] for row in existing_rows):
        raise ValueError("Duplicate model names; existing PoWR models are never overwritten")
    output.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{output.name}-import-", dir=output.parent))
    try:
        (staging / "spectra").mkdir()
        rows = []
        for family, model, parameters, normalized, calibrated in pairs:
            arrays = read_pair(normalized, calibrated)
            name = f"{family}_{model}"
            relpath = f"spectra/{name}.npz"
            write_compact_spectrum(staging / relpath, arrays, "powr")
            record(normalized)
            record(calibrated)
            wave = arrays["wavelength_angstrom"]
            rows.append({
                "grid": "powr", "model_name": name, "atmosphere_family": {**FAMILIES, **OB_FAMILIES}[family],
                "model_family": "ob" if family in OB_FAMILIES else "wr",
                **parameters, "spectrum_relpath": relpath,
                "points": len(wave), "wavelength_min_angstrom": float(wave[0]),
                "wavelength_max_angstrom": float(wave[-1]), "wavelength_convention": "vacuum",
                "source_wavelength_convention": "air", "flux_convention": "flux_at_10pc",
                "flux_unit": "erg s-1 cm-2 Angstrom-1", "fit_eligible": True,
                "negative_flux_points": 0, "available_arrays": list(arrays),
                "member_products": ["optical", "normalized", "flux"],
            })
        new_count = len(rows)
        rows = existing_rows + rows
        fields = list(dict.fromkeys(key for row in rows for key in row))
        with (staging / "models.csv").open("w", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields)
            writer.writeheader()
            for row in rows:
                writer.writerow({key: json.dumps(value) if isinstance(value, list) else value
                                 for key, value in row.items()})
        previous_models = existing_manifest.get("models", [])
        manifest_models = previous_models + rows[len(existing_rows):]
        (staging / "manifest.json").write_text(json.dumps({
            "grid": "powr", "reference": REFERENCE, "source": str(source),
            "created_utc": datetime.now(timezone.utc).isoformat(), "total_models": len(rows),
            "storage_format": STORAGE_FORMAT, "wavelength_convention": "vacuum",
            "source_wavelength_convention": "air", "source_flux_convention": "log10_flux_at_10pc",
            "temperature_convention": "T* at inner boundary; T_2/3 retained separately",
            "files": provenance, "models": manifest_models,
            "excluded_ob_models": existing_manifest.get("excluded_ob_models", []) + excluded,
            "previous_imports": existing_manifest.get("previous_imports", []) + ([{
                "source": existing_manifest.get("source"),
                "created_utc": existing_manifest.get("created_utc"),
                "files": existing_manifest.get("files", []),
            }] if existing_manifest else []),
        }, indent=2) + "\n")
        if output.exists():
            # Publish the enlarged index last. Readers can continue using every
            # old model while new immutable files are installed. A failed merge
            # leaves the old index usable and never replaces an existing spectrum.
            for file in sorted((staging / "spectra").iterdir()):
                destination = output / "spectra" / file.name
                if destination.exists():
                    if file.name.startswith("_wavelength_"):
                        with np.load(file) as new, np.load(destination) as old:
                            same = np.array_equal(new["wavelength_angstrom"], old["wavelength_angstrom"])
                    else:
                        new, old = load_spectrum(file), load_spectrum(destination)
                        same = new.keys() == old.keys() and all(np.array_equal(new[k], old[k]) for k in new)
                    if not same:
                        raise ValueError(f"Existing spectrum/axis differs: {destination}")
                else:
                    atomic_write(destination, file.read_bytes())
            old_manifest = (output / "manifest.json").read_bytes()
            try:
                os.replace(staging / "manifest.json", output / "manifest.json")
                os.replace(staging / "models.csv", output / "models.csv")
            except BaseException:
                (staging / "restore_manifest.json").write_bytes(old_manifest)
                os.replace(staging / "restore_manifest.json", output / "manifest.json")
                raise
            shutil.rmtree(staging)
        else:
            staging.rename(output)
    except BaseException:
        shutil.rmtree(staging)
        raise
    log(f"Imported {new_count} PoWR spectra into {output} ({len(rows)} models total)")
    if excluded:
        log(f"Excluded {len(excluded)} incomplete OB models; reasons recorded in manifest.json")
    return new_count


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=Path("~/PoWR"))
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    parser.add_argument("--append", action="store_true", help="Add new models to an existing PoWR index")
    parser.add_argument("--allow-incomplete-ob", action="store_true",
                        help="Import complete OB pairs only and record missing models as exclusions")
    args = parser.parse_args()
    import_grid(args.source, args.output, append=args.append, allow_incomplete_ob=args.allow_incomplete_ob)


if __name__ == "__main__":
    main()
