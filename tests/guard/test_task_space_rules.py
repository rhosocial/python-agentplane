# tests/guard/test_task_space_rules.py
"""Guard rules for the task-space contract package.

Task space is the framework's first Pydantic-backed contract package and one
of its dual-track packages. The invariants are:

* no global state, no module-level free functions (except ``__getattr__``),
  and only constants at module scope;
* the only third-party import is Pydantic, which is an extra rather than a
  core dependency;
* the sync and async tracks never import each other and use no bridges;
* every ``X`` / ``AsyncX`` pair exposes the same public methods, with one
  synchronous and one asynchronous definition.
"""

from __future__ import annotations

import ast
import inspect
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from rhosocial.agentplane.guard import assert_no_bridges
from rhosocial.agentplane.task_space import (
    AsyncInMemoryTaskManager,
    AsyncInMemoryTaskRunStore,
    AsyncInMemoryTaskSpaceCatalog,
    AsyncTaskManager,
    AsyncTaskSpaceRuntime,
    InMemoryTaskManager,
    InMemoryTaskRunStore,
    InMemoryTaskSpaceCatalog,
    TaskManager,
    TaskSpaceRuntime,
)

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane" / "task_space"
ALLOWED_EXTERNAL = frozenset({"pydantic"})
FORBIDDEN_MODULES = ("fastapi", "flask", "mcp", "httpx", "starlette", "sqlalchemy")


def _modules() -> list[Path]:
    modules = sorted(PACKAGE.rglob("*.py"))
    assert modules, "the task_space package has no modules"
    return modules


def _trees() -> Iterator[tuple[Path, ast.Module]]:
    for path in _modules():
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def test_task_space_has_no_global_or_nonlocal_statements() -> None:
    for path, tree in _trees():
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Global), f"{path}:{node.lineno}: global"
            assert not isinstance(node, ast.Nonlocal), f"{path}:{node.lineno}: nonlocal"


def test_task_space_has_no_module_level_free_functions() -> None:
    for path, tree in _trees():
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                assert node.name == "__getattr__", f"{path}: module-level function {node.name}"


def test_task_space_module_state_is_constant() -> None:
    for path, tree in _trees():
        for node in tree.body:
            names: list[str] = []
            if isinstance(node, ast.Assign):
                names = [target.id for target in node.targets if isinstance(target, ast.Name)]
            elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
                if isinstance(node.annotation, ast.Name) and node.annotation.id == "TypeAlias":
                    continue
                names = [node.target.id]
            for name in names:
                assert (
                    name == "__all__" or name.isupper()
                ), f"{path}: module-level name {name!r} is not a constant"


def test_task_space_imports_only_stdlib_pydantic_and_itself() -> None:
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
                assert (
                    root in sys.stdlib_module_names or root in ALLOWED_EXTERNAL
                ), f"{path}: imports {root!r}"
                assert root not in FORBIDDEN_MODULES, f"{path}: imports protocol kernel {root!r}"


def test_task_space_keeps_the_tracks_isolated_and_bridge_free() -> None:
    assert_no_bridges(PACKAGE)
    for path in PACKAGE.rglob("sync.py"):
        modules = _imported_modules(path)
        assert not any(
            "async_" in name for name in modules
        ), f"{path}: sync module imports async track: {modules}"
    for path in PACKAGE.rglob("async_.py"):
        modules = _imported_modules(path)
        assert not any(
            name.endswith("sync") or ".sync" in name for name in modules
        ), f"{path}: async module imports sync track: {modules}"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _public_api(cls: type[Any]) -> dict[str, str]:
    api: dict[str, str] = {}
    for name, value in cls.__dict__.items():
        if name.startswith("_"):
            continue
        if isinstance(value, property):
            api[name] = "property"
        elif inspect.isfunction(value):
            api[name] = "async" if inspect.iscoroutinefunction(value) else "sync"
    return api


def test_task_space_sync_async_classes_are_paired() -> None:
    pairs = (
        (TaskSpaceRuntime, AsyncTaskSpaceRuntime),
        (InMemoryTaskSpaceCatalog, AsyncInMemoryTaskSpaceCatalog),
        (InMemoryTaskRunStore, AsyncInMemoryTaskRunStore),
        (InMemoryTaskManager, AsyncInMemoryTaskManager),
        (TaskManager, AsyncTaskManager),
    )
    for sync_cls, async_cls in pairs:
        sync_api = _public_api(sync_cls)
        async_api = _public_api(async_cls)
        assert (
            sync_api.keys() == async_api.keys()
        ), f"{sync_cls.__name__} / {async_cls.__name__} method names differ"
        for name, kind in sync_api.items():
            if kind == "property":
                assert async_api[name] == "property"
            else:
                assert kind == "sync", f"{sync_cls.__name__}.{name} must be def"
                assert async_api[name] == "async", f"{async_cls.__name__}.{name} must be async def"
