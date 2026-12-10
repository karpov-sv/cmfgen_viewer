"""Grid config definitions independent of Flask."""

from __future__ import annotations

import re
from pathlib import Path

GRID_FIT_SOURCE_CMFGEN = "cmfgen"


GRID_FIT_SOURCE_TLUSTY = "tlusty"
GRID_FIT_SOURCE_BOSZ = "bosz"
GRID_FIT_SOURCE_PHOENIX = "phoenix"
GRID_FIT_SOURCE_POWR = "powr"
NPZ_GRID_FIT_SOURCES = {GRID_FIT_SOURCE_POWR, GRID_FIT_SOURCE_TLUSTY, GRID_FIT_SOURCE_BOSZ, GRID_FIT_SOURCE_PHOENIX}


GRID_FIT_SOURCE_VALUES = {GRID_FIT_SOURCE_CMFGEN, *NPZ_GRID_FIT_SOURCES}
BOSZ_DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "data" / "bosz"
POWR_DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "data" / "powr"
PHOENIX_DEFAULT_ROOT = Path(__file__).resolve().parent.parent / "data" / "phoenix"


TLUSTY_DEFAULT_ROOT = (
    Path(__file__).resolve().parent.parent / "data" / "tlusty"
).resolve()


TLUSTY_FIT_MAX_MODEL_POINTS = 20000


TLUSTY_CONFIDENCE_PARAM_SPECS = (
    {"key": "teff_k", "label": "Teff", "unit": "K", "integer": True},
    {"key": "log_g", "label": "log g", "unit": "", "integer": False},
    {"key": "z_over_zsun", "label": "Z/Zsun", "unit": "", "integer": False},
    {"key": "vturb_km_s", "label": "vturb", "unit": "km/s", "integer": True},
    {"key": "r_trans_rsun", "label": "Rt", "unit": "Rsun", "integer": False},
    {"key": "log_mdot_msun_yr", "label": "log Mdot", "unit": "Msun/yr", "integer": False},
    {"key": "v_inf_km_s", "label": "v_inf", "unit": "km/s", "integer": False},
)


TLUSTY_CHI2_CONFIDENCE_LEVELS = (
    {"label": "68%", "delta_chi2": 1.0},
    {"label": "90%", "delta_chi2": 2.705543454095404},
    {"label": "95%", "delta_chi2": 3.841458820694124},
)


TLUSTY_CONFIDENCE_PHOTOMETRY_STRICT_REDUCED_CHI2_MAX = 2.0


TLUSTY_OSTAR_METALLICITY_MAP = {
    "C": 2.0,
    "G": 1.0,
    "L": 0.5,
    "S": 0.2,
    "T": 0.1,
    "V": 0.03,
    "W": 0.01,
    "X": 0.003,
    "Y": 0.001,
    "Z": 0.0001,
}


TLUSTY_BSTAR_METALLICITY_MAP = {
    "BC": 2.0,
    "BG": 1.0,
    "BL": 0.5,
    "BS": 0.2,
    "BT": 0.1,
    "BZ": 0.0,
}


TLUSTY_MODEL_NAME_RE = re.compile(
    r"^(?P<code>[A-Za-z]+)"
    r"(?P<teff>\d{4,5})"
    r"g(?P<logg>\d{3})"
    r"(?:v(?P<vturb>\d+))?"
    r"(?P<tag>[A-Za-z0-9_]*)$"
)


TLUSTY_MODEL_SUFFIXES = (
    ".flux",
    ".cont",
    ".continuum",
    ".hhe",
    ".uv",
    ".uvb",
    ".uvby",
    ".opt",
    ".optical",
    ".vis",
    ".spec",
    ".sp",
)


def normalize_grid_fit_source(raw_source: object) -> str:
    source = str(raw_source or GRID_FIT_SOURCE_CMFGEN).strip().lower()
    if source not in GRID_FIT_SOURCE_VALUES:
        return GRID_FIT_SOURCE_CMFGEN
    return source


def grid_fit_source_label(source: str) -> str:
    normalized = normalize_grid_fit_source(source)
    if normalized == GRID_FIT_SOURCE_POWR:
        return "PoWR Grid"
    if normalized == GRID_FIT_SOURCE_TLUSTY:
        return "TLUSTY Grid"
    if normalized == GRID_FIT_SOURCE_BOSZ:
        return "BOSZ Grid"
    if normalized == GRID_FIT_SOURCE_PHOENIX:
        return "PHOENIX Grid"
    return "Cached CMFGEN Models"


def tlusty_root_path(config: dict[str, object]) -> Path:
    raw = str(config.get("tlusty_root", str(TLUSTY_DEFAULT_ROOT)))
    return Path(raw).expanduser().resolve()


def npz_grid_root_path(config: dict[str, object], source: str) -> Path:
    if source == GRID_FIT_SOURCE_POWR:
        return Path(str(config.get("powr_root", POWR_DEFAULT_ROOT))).expanduser().resolve()
    if source == GRID_FIT_SOURCE_PHOENIX:
        return Path(str(config.get("phoenix_root", PHOENIX_DEFAULT_ROOT))).expanduser().resolve()
    if source == GRID_FIT_SOURCE_BOSZ:
        return Path(str(config.get("bosz_root", BOSZ_DEFAULT_ROOT))).expanduser().resolve()
    return tlusty_root_path(config)
