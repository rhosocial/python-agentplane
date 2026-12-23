# tests/guard/test_assist_rules.py
"""Guard rules for the assist contract package.

Same style as the other guard tests: static, path-based, and phrased as
invariants of the package rather than of one file. The three rules are the
organisation's: no global state, no module-level free functions, and a core
that imports only the standard library.
"""

from __future__ import annotations

import ast
import sys
from collections.abc import Iterator
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane" / "assist"


def _modules() -> list[Path]:
    modules = sorted(PACKAGE.rglob("*.py"))
    assert modules, "the assist package has no modules"
    return modules


def _trees() -> Iterator[tuple[Path, ast.Module]]:
    for path in _modules():
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def test_assist_has_no_global_or_nonlocal_statements() -> None:
    for path, tree in _trees():
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Global), f"{path}:{node.lineno}: global"
            assert not isinstance(node, ast.Nonlocal), f"{path}:{node.lineno}: nonlocal"


def test_assist_has_no_module_level_free_functions() -> None:
    for path, tree in _trees():
        for node in tree.body:
            assert not isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ), f"{path}: module-level function {node.name}"


def test_assist_module_state_is_constant() -> None:
    for path, tree in _trees():
        for node in tree.body:
            names: list[str] = []
            if isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if isinstance(node.annotation, ast.Name) and node.annotation.id == "TypeAlias":
                    continue  # a type alias is a constant by the organisation's rule
                names = [node.target.id]
            for name in names:
                assert (
                    name == "__all__" or name.isupper()
                ), f"{path}: module-level name {name!r} is not a constant"


def test_assist_imports_only_the_standard_library() -> None:
    for path, tree in _trees():
        for node in ast.walk(tree):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                if node.level or not node.module:
                    continue
                roots = [node.module.split(".")[0]]
            for root in roots:
                assert root in sys.stdlib_module_names, f"{path}: imports {root!r}"
