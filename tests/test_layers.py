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
    "core": "core config_options job_store live_events workflow_permissions",
    "model": """
        checkpoint_health control_files correction_history history_inputs lte_cleanup lte_hydro_diagnostics
        lte_structure_seed model_activity model_convergence model_detection model_editor model_history
        model_initialization model_metadata model_preflight model_quality model_quick_editor model_reseed
        model_staging model_summary model_templates pop_initialization process_monitor recovery_files
        runner_controls runner_restart runner_validation solver_notices structure_update
    """,
    "spectra": """
        cache_jobs fit_regions grid_catalog grid_config grid_fitting grid_jobs grid_storage hr_diagram
        observed_spectrum photometry_sampling spectrum_constants spectrum_fitting spectrum_io spectrum_options
        spectrum_plots spectrum_transforms summary_cache summary_jobs upload_service vizier_photometry wavelengths
    """,
    "parsers": "parsers",
    "runner": """
        checkpoint_physics detached_jobs detached_worker hydro_lte_alignment model_full_cleanup
        model_run_diagnostics model_run_workflow model_runtime model_workflow native_crash native_diagnostics
        native_version radiation_cache runner runner_child runner_cleanup runner_config runner_output
        runner_preparation runner_promotion runner_recipe runner_status workflow_plan workflow_preflight
    """,
    "auto.entry": "auto_entry",
    "auto": """
        auto_convergence_remedies auto_diagnostics auto_history auto_hydro auto_native_cycle auto_native_events
        auto_native_updates auto_ng auto_performance auto_policies auto_recovery auto_trial_resume bounded_ng
        global_ng main_recommendations moment_diagnostics opacity_recovery population_projection
        retrospective_diagnostics runner_auto
    """,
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
    return _LAYER_OF.get(short) or _LAYER_OF.get(short.split(".")[0] if "." in short else "")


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
            if target == PACKAGE or target_layer in (None, layer) or target_layer in ALLOWED[layer]:
                continue
            violations.append(f"{path.relative_to(ROOT)}:{line} ({layer}) imports {target} ({target_layer})")
    assert not violations, "Imports against the layer order:\n" + "\n".join(sorted(set(violations)))
