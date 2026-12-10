"""Package modules must not reach into another module's underscore names."""

from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[1] / "cmfgen_viewer"


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _module_refs(path: Path, tree: ast.AST) -> set[str]:
    """Local names bound to package modules, e.g. ``from . import runner``."""
    refs = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").startswith("cmfgen_viewer")):
            for alias in node.names:
                if node.module in (None, "cmfgen_viewer") or (PACKAGE / f"{alias.name}.py").exists():
                    refs.add(alias.asname or alias.name)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.startswith("cmfgen_viewer.") and alias.asname:
                    refs.add(alias.asname)
    return refs


def test_no_cross_module_private_names() -> None:
    violations = []
    for path in sorted(PACKAGE.rglob("*.py")):
        tree = ast.parse(path.read_text())
        refs = _module_refs(path, tree)
        relative = path.relative_to(PACKAGE.parent)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and (node.level or (node.module or "").startswith("cmfgen_viewer")):
                for alias in node.names:
                    if _private(alias.name):
                        violations.append(f"{relative}:{node.lineno} imports {alias.name}")
            elif (isinstance(node, ast.Attribute) and _private(node.attr)
                  and isinstance(node.value, ast.Name) and node.value.id in refs):
                violations.append(f"{relative}:{node.lineno} uses {node.value.id}.{node.attr}")
    assert not violations, "Make these names public in their owner module:\n" + "\n".join(violations)
