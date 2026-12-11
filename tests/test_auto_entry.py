"""Every implementation the automatic-convergence entry names exists."""

import ast
import importlib
import inspect

from cmfgen_viewer.runner.auto import entry


def test_entry_lookups_resolve() -> None:
    package = entry.__package__
    calls = [node for node in ast.walk(ast.parse(inspect.getsource(entry)))
             if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "_call"]
    assert calls
    for call in calls:
        module, name = (arg.value for arg in call.args[:2])
        assert hasattr(importlib.import_module(f"{package}.{module}"), name), (module, name)
    attempts, iterations = entry.default_budgets()
    assert attempts > 0 and iterations > 0
    assert entry.main_evidence_files()
