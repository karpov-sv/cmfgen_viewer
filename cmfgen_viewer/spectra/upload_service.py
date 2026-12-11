"""Create complete observed-spectrum bundles, rolling back failed uploads."""

from __future__ import annotations

import math
import shutil
import time
from io import BytesIO
from pathlib import Path
from typing import BinaryIO

from werkzeug.utils import secure_filename
from .wavelengths import normalize_wavelength_medium

from .observed_spectrum import normalize_photometry_table, parse_uploaded_spectrum, uploaded_photometry_table
from .upload_store import generate_upload_token, remove_upload_bundle, write_upload_manifest


def create_upload_bundle(
    upload_root: Path,
    *,
    filename: str,
    stream: BinaryIO,
    flux_mode: str = "auto",
    lambda_min: float | None = None,
    lambda_max: float | None = None,
    photometry: bool = False,
    empty_photometry: bool = False,
    wavelength_medium: str = "air",
) -> dict[str, object]:
    """Persist a source and its manifest as one operation.

    The caller owns the input stream. A bundle is discoverable only after its
    manifest is committed; any save, parse, or manifest failure removes it.
    """
    wavelength_medium = normalize_wavelength_medium(wavelength_medium)
    safe_name = secure_filename(filename) or "observed-spectrum"
    suffix = ".phot" if photometry else Path(safe_name).suffix.lower() or ".dat"
    token = generate_upload_token()
    token_dir = upload_root / token
    token_dir.mkdir(parents=True, exist_ok=False)
    stored_name = f"source{suffix}"
    try:
        source = token_dir / stored_name
        with source.open("wb") as destination:
            shutil.copyfileobj(stream, destination)
        canonical = uploaded_photometry_table(source)
        original_stored_name = ""
        if canonical is not None:
            original_stored_name = stored_name
            stored_name = "source.phot"
            source = token_dir / stored_name
            source.write_text(canonical, encoding="utf-8")
        if photometry and empty_photometry:
            parsed = {
                "detected_flux_mode": "absolute",
                "flux_mode": "absolute",
                "format": "photometry-text",
                "observation_type": "photometry",
                "wavelength": [],
            }
        else:
            parsed = parse_uploaded_spectrum(
                source,
                flux_mode=flux_mode,
                lambda_min=lambda_min,
                lambda_max=lambda_max,
            )
        manifest = {
            "token": token,
            "filename": safe_name,
            "stored_name": stored_name,
            "requested_flux_mode": flux_mode,
            "wavelength_medium": wavelength_medium,
            "detected_flux_mode": str(parsed.get("detected_flux_mode", "")),
            "resolved_flux_mode": str(parsed.get("flux_mode", "")),
            "format": str(parsed.get("format", "")),
            "observation_type": str(parsed.get("observation_type", "spectrum")),
            "points": len(parsed.get("wavelength", [])),
            "created_at": time.time(),
        }
        if original_stored_name:
            manifest["original_stored_name"] = original_stored_name
        write_upload_manifest(upload_root, token, manifest)
    except Exception:
        remove_upload_bundle(upload_root, token)
        raise
    return manifest


def create_photometry_bundle(
    *,
    upload_root: Path,
    filename: str,
    photometry_table: str,
    lambda_min: float,
    lambda_max: float,
) -> str:
    canonical_table = normalize_photometry_table(photometry_table)
    manifest = create_upload_bundle(
        upload_root,
        filename=filename,
        stream=BytesIO(canonical_table.encode("utf-8")),
        flux_mode="absolute",
        lambda_min=lambda_min,
        lambda_max=lambda_max,
        photometry=True,
        wavelength_medium="vacuum",
        empty_photometry=not canonical_table,
    )
    return str(manifest["token"])


def replace_photometry_table(
    source_path: Path,
    table: str,
    *,
    lambda_min: float,
    lambda_max: float,
    allow_empty: bool,
) -> dict[str, object]:
    """Store a photometry upload's new table in canonical form and parse it.

    An empty table is accepted only with allow_empty. If writing or parsing
    fails, the previous table is restored and the error propagates.
    """
    try:
        previous_content = source_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        previous_content = ""
    try:
        canonical_table = normalize_photometry_table(table)
        source_path.write_text(canonical_table, encoding="utf-8")
        if canonical_table or not allow_empty:
            return parse_uploaded_spectrum(
                source_path,
                flux_mode="absolute",
                lambda_min=lambda_min,
                lambda_max=lambda_max,
                observation_type="photometry",
            )
        return {
            "detected_flux_mode": "absolute",
            "flux_mode": "absolute",
            "format": "photometry-text",
            "observation_type": "photometry",
            "wavelength": [],
        }
    except Exception:
        try:
            source_path.write_text(previous_content, encoding="utf-8")
        except OSError:
            pass
        raise


def photometry_manifest(
    token: str,
    entry: dict[str, object],
    parsed: dict[str, object],
    *,
    filename: str,
) -> dict[str, object]:
    """The updated manifest of an edited photometry upload, keeping its creation time."""
    created_at_raw = entry.get("created_at", time.time())
    try:
        created_at = float(created_at_raw)
    except (TypeError, ValueError):
        created_at = time.time()
    if not math.isfinite(created_at):
        created_at = time.time()

    manifest = {
        "token": token,
        "filename": filename,
        "stored_name": str(entry.get("stored_name", "")).strip(),
        "requested_flux_mode": "absolute",
        "wavelength_medium": entry.get("wavelength_medium", "air"),
        "detected_flux_mode": str(parsed.get("detected_flux_mode", "")),
        "resolved_flux_mode": str(parsed.get("flux_mode", "")),
        "format": str(parsed.get("format", "")),
        "observation_type": str(parsed.get("observation_type", "photometry")),
        "points": len(parsed.get("wavelength", [])),
        "created_at": created_at,
        "updated_at": time.time(),
    }
    if entry.get("original_stored_name"):
        manifest["original_stored_name"] = entry["original_stored_name"]
    return manifest

