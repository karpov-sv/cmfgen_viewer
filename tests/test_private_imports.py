"""Package modules must not reach into another module's underscore names."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "cmfgen_viewer"


def _private(name: str) -> bool:
    return name.startswith("_") and not name.startswith("__")


def _is_module(dotted: str) -> bool:
    path = ROOT.joinpath(*dotted.split("."))
    return path.with_suffix(".py").is_file() or (path / "__init__.py").is_file()


def _module_name(path: Path) -> str:
    parts = list(path.relative_to(ROOT).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def _resolve_from(path: Path, node: ast.ImportFrom) -> str | None:
    """Absolute module named by a ``from ... import`` statement."""
    if node.level == 0:
        return node.module
    package = _module_name(path).split(".")
    if path.name != "__init__.py":
        package = package[:-1]
    package = package[: len(package) - (node.level - 1)]
    return ".".join(package + ([node.module] if node.module else []))


def _module_bindings(path: Path, tree: ast.AST) -> dict[str, str]:
    """Local names bound to package modules, mapped to their full dotted path."""
    bindings = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name.split(".")[0] != PACKAGE:
                    continue
                if alias.asname:
                    bindings[alias.asname] = alias.name
                else:
                    bindings[PACKAGE] = PACKAGE
        elif isinstance(node, ast.ImportFrom):
            source = _resolve_from(path, node)
            if not source or source.split(".")[0] != PACKAGE:
                continue
            for alias in node.names:
                if _is_module(f"{source}.{alias.name}"):
                    bindings[alias.asname or alias.name] = f"{source}.{alias.name}"
    return bindings


def _accessed_name(node: ast.Attribute, bindings: dict[str, str]) -> tuple[str, str] | None:
    """For ``a.b.c`` rooted at a package module, return (module, first non-module name)."""
    chain = []
    value: ast.expr = node
    while isinstance(value, ast.Attribute):
        chain.append(value.attr)
        value = value.value
    if not isinstance(value, ast.Name) or value.id not in bindings:
        return None
    module = bindings[value.id]
    for attr in reversed(chain):
        if not _is_module(f"{module}.{attr}"):
            return module, attr
        module = f"{module}.{attr}"
    return None


def find_violations(path: Path) -> list[str]:
    tree = ast.parse(path.read_text())
    bindings = _module_bindings(path, tree)
    relative = path.relative_to(ROOT)
    found = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = _resolve_from(path, node)
            if source and source.split(".")[0] == PACKAGE:
                for alias in node.names:
                    if _private(alias.name):
                        found.add(f"{relative}:{node.lineno} imports {source}.{alias.name}")
        elif isinstance(node, ast.Attribute):
            accessed = _accessed_name(node, bindings)
            if accessed and _private(accessed[1]):
                found.add(f"{relative}:{node.lineno} uses {accessed[0]}.{accessed[1]}")
    return sorted(found)


def test_no_cross_module_private_names() -> None:
    violations = [v for path in sorted((ROOT / PACKAGE).rglob("*.py")) for v in find_violations(path)]
    assert not violations, "Make these names public in their owner module:\n" + "\n".join(violations)


def test_guard_recognizes_every_import_form(tmp_path, monkeypatch) -> None:
    root = tmp_path
    package = root / PACKAGE
    (package / "sub").mkdir(parents=True)
    for name in ("__init__.py", "owner.py", "sub/__init__.py", "sub/inner.py"):
        (package / name).write_text("")
    cases = {
        "absolute_plain.py": "import cmfgen_viewer.owner\ncmfgen_viewer.owner._hidden\n",
        "absolute_alias.py": "import cmfgen_viewer.owner as o\no._hidden\n",
        "from_package.py": "from cmfgen_viewer import owner\nowner._hidden\n",
        "relative_module.py": "from . import owner\nowner._hidden = 1\n",
        "relative_name.py": "from .owner import _hidden\n",
        "sub/parent_name.py": "from ..owner import _hidden\n",
        "sub/parent_module.py": "from .. import owner\nowner._hidden\n",
        "nested_alias.py": "from .sub import inner as i\ni._hidden\n",
        "nested_chain.py": "import cmfgen_viewer.sub.inner\ncmfgen_viewer.sub.inner._hidden\n",
        "function_level.py": "def f():\n    from .owner import _hidden\n",
    }
    for name, source in cases.items():
        (package / name).write_text(source)
    (package / "allowed.py").write_text(
        "import cmfgen_viewer.owner\nfrom . import owner\nowner.public\nowner.__name__\nself = 1\n"
    )
    monkeypatch.setattr(sys.modules[__name__], "ROOT", root)
    for name in cases:
        assert find_violations(package / name), name
    assert not find_violations(package / "allowed.py")
