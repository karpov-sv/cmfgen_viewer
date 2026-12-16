"""Directories the viewer reads, anchored here so module moves cannot change them.

The viewer runs from a checkout and is not installed: package data lives inside
the package directory, and imported grids, documentation and the summary cache
live in the checkout around it.
"""

from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent.parent
CHECKOUT_ROOT = PACKAGE_DIR.parent

TEMPLATES_DIR = PACKAGE_DIR / "templates"
STATIC_DIR = PACKAGE_DIR / "static"
PACKAGED_TEMPLATE_ROOT = PACKAGE_DIR / "data" / "templates"
SPECTRAL_LINES_FILE = PACKAGE_DIR / "data" / "spectral_lines.json"

DOCS_DIR = CHECKOUT_ROOT / "doc"
DATA_DIR = CHECKOUT_ROOT / "data"
SUMMARY_CACHE_DB = CHECKOUT_ROOT / "model_summary_cache.sqlite"
