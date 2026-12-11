"""Load stored uploads for plotting and fitting with the settings recorded at upload time."""

from __future__ import annotations

from pathlib import Path

from .observed_spectrum import parse_uploaded_spectrum

OVERLAY_MEDIUM_CONFLICT = (
    "Observed overlays must share a wavelength convention. Update the Air/Vacuum property "
    "on their upload pages or view them separately."
)


def upload_root_path(config: dict[str, object]) -> Path:
    """The configured upload directory, resolved."""
    root = str(config.get("upload_root", "/tmp/cmfgen_viewer_uploads"))
    return Path(root).expanduser().resolve()


def upload_source_path(upload_root: Path, token: str, entry: dict[str, object]) -> Path | None:
    """The upload's stored data file, or None when it is missing."""
    stored_name = str(entry.get("stored_name", ""))
    path = upload_root / token / stored_name if stored_name else None
    return path if path is not None and path.is_file() else None


def load_upload(
    entry: dict[str, object],
    source_path: Path,
    *,
    lambda_min: float,
    lambda_max: float,
) -> dict[str, object]:
    """Parse an upload with its requested flux mode and observation type.

    The result is named after the uploaded file. Parsing errors propagate, so
    each caller reports them in its own way.
    """
    flux_mode = str(entry.get("requested_flux_mode", "auto")).strip().lower() or "auto"
    parsed = parse_uploaded_spectrum(
        source_path,
        flux_mode=flux_mode,
        lambda_min=lambda_min,
        lambda_max=lambda_max,
        observation_type=str(entry.get("observation_type", "")),
    )
    parsed["name"] = str(entry.get("filename", source_path.name))
    return parsed


def load_observed_overlays(
    upload_root: Path,
    manifests: list[dict[str, object]],
    tokens: list[str],
    *,
    lambda_min: float,
    lambda_max: float,
    view_mode: str,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[str]]:
    """Load the selected uploads, given the root's manifest entries, as plot overlays.

    Returns the parsed overlays, their manifest entries, and warnings for
    uploads that are missing, unreadable, or use a different wavelength
    convention than an earlier overlay of the same flux mode.
    """
    available = {str(entry.get("token", "")): entry for entry in manifests}
    overlays: list[dict[str, object]] = []
    entries: list[dict[str, object]] = []
    warnings: list[str] = []
    expected_flux = "absolute" if view_mode == "both" else "normalized"
    for token in tokens:
        entry = available.get(token)
        if entry is None:
            warnings.append(f"Uploaded spectrum token '{token}' is not available.")
            continue
        source_path = upload_source_path(upload_root, token, entry)
        if source_path is None:
            warnings.append(f"Uploaded spectrum '{entry.get('filename', token)}' file is missing.")
            continue
        try:
            parsed = load_upload(entry, source_path, lambda_min=lambda_min, lambda_max=lambda_max)
        except Exception as exc:
            warnings.append(f"Uploaded spectrum '{entry.get('filename', source_path.name)}' failed to load: {exc}")
            continue
        parsed["token"] = token
        compatible = [item for item in overlays if item.get("flux_mode") == expected_flux]
        if (parsed.get("flux_mode") == expected_flux and compatible
                and parsed.get("wavelength_medium") != compatible[0].get("wavelength_medium")):
            warnings.append(OVERLAY_MEDIUM_CONFLICT)
            continue
        overlays.append(parsed)
        entries.append(entry)
        for warning in parsed.get("warnings", []):
            warnings.append(f"Uploaded {entry.get('filename', source_path.name)}: {warning}")
    return overlays, entries, warnings
