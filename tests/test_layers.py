"""Package modules import only from the layers their own layer may use.

Every package module belongs to exactly one layer, listed below. A new module
must be added here. Layers, from the bottom up:

- formats:    file-format reading primitives
- core:       generic infrastructure with no CMFGEN-specific policy
- model:      model files, controls, checkpoints, history, and their inspection
- spectra:    spectra, photometry, model grids and summaries
- parsers:    file previews for the viewer
- runner:     preparing, running, inspecting and cleaning up CMFGEN runs
- auto.entry: the runner's only entry into automatic convergence
- auto:       automatic convergence
- web:        Flask application, routes, CLI front ends
"""

from __future__ import annotations

import ast
from pathlib import Path

from test_private_imports import ROOT, _is_module, _module_name, _resolve_from

PACKAGE = "cmfgen_viewer"

LAYER_MODULES = {
    "formats": "formats",
    "core": "core",
    "model": "model",
    "spectra": "spectra",
    "parsers": "parsers",
    "runner": "runner",
    "auto.entry": "runner.auto.entry",
    "auto": "runner.auto",
    # Route modules (*_views) belong here too, by name.
    "web": "__main__ app browser cli documentation model_cli model_navigation syntax view_common views",
}

_BELOW_SPECTRA = {"formats", "core", "model"}
ALLOWED = {
    "formats": set(),
    "core": {"formats"},
    "model": {"formats", "core"},
    "spectra": _BELOW_SPECTRA,
    "parsers": _BELOW_SPECTRA,
    "runner": _BELOW_SPECTRA | {"spectra", "auto.entry"},
    "auto.entry": _BELOW_SPECTRA | {"spectra", "runner", "auto"},
    "auto": _BELOW_SPECTRA | {"spectra", "runner", "auto.entry"},
    "web": set(LAYER_MODULES),
}

_LAYER_OF = {name: layer for layer, names in LAYER_MODULES.items() for name in names.split()}


def layer_of(module: str) -> str | None:
    """Layer of a dotted module path, or None if the table does not list it."""
    short = module.removeprefix(f"{PACKAGE}.")
    if module == PACKAGE:
        return "web"
    if short.endswith("_views"):
        return "web"
    parts = short.split(".")
    for end in range(len(parts), 0, -1):  # the longest listed prefix wins
        layer = _LAYER_OF.get(".".join(parts[:end]))
        if layer:
            return layer
    return None


def package_modules() -> list[tuple[Path, str]]:
    return [(path, _module_name(path)) for path in sorted((ROOT / PACKAGE).rglob("*.py"))]


def modules_in(*layers: str) -> list[str]:
    return [module for _, module in package_modules() if layer_of(module) in layers]


def imported_modules(path: Path) -> list[tuple[int, str]]:
    """Package modules imported anywhere in *path*, including inside functions."""
    found = []
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.ImportFrom):
            source = _resolve_from(path, node)
            if not source or source.split(".")[0] != PACKAGE:
                continue
            for alias in node.names:
                target = f"{source}.{alias.name}"
                found.append((node.lineno, target if _is_module(target) else source))
        elif isinstance(node, ast.Import):
            found += [(node.lineno, alias.name) for alias in node.names if alias.name.split(".")[0] == PACKAGE]
    return found


def test_every_module_has_a_layer() -> None:
    unassigned = [module for _, module in package_modules() if layer_of(module) is None]
    assert not unassigned, f"Add these modules to LAYER_MODULES in {Path(__file__).name}: {unassigned}"


def test_table_lists_only_existing_modules() -> None:
    existing = {module.removeprefix(f"{PACKAGE}.") for _, module in package_modules()}
    stale = [name for name in _LAYER_OF if name not in existing and not any(m.startswith(name + ".") for m in existing)]
    assert not stale, f"Remove these names from LAYER_MODULES: {stale}"


def test_imports_follow_the_layers() -> None:
    violations = []
    for path, module in package_modules():
        layer = layer_of(module)
        for line, target in imported_modules(path):
            target_layer = layer_of(target)
            if target_layer in (None, layer) or target_layer in ALLOWED[layer]:
                continue
            violations.append(f"{path.relative_to(ROOT)}:{line} ({layer}) imports {target} ({target_layer})")
    assert not violations, "Imports against the layer order:\n" + "\n".join(sorted(set(violations)))


def test_subpackage_initializers_import_nothing() -> None:
    """Importing one module of a subpackage must not load its siblings."""
    eager = []
    for path in sorted((ROOT / PACKAGE).rglob("__init__.py")):
        if path.parent == ROOT / PACKAGE:
            continue  # the root initializer exposes create_app lazily, inside a function
        if path.parent == ROOT / PACKAGE / "parsers":
            continue  # the preview registry itself; it imports every parser by design
        tree = ast.parse(path.read_text())
        if any(isinstance(node, (ast.Import, ast.ImportFrom)) for node in ast.walk(tree)):
            eager.append(str(path.relative_to(ROOT)))
    assert not eager, f"Keep these package initializers free of imports: {eager}"
