# tests/guard/test_task_space_storage_rules.py
"""Guard rules for the optional task-manager storage package.

The storage package is the one place in the framework that talks to a database,
and the rule is that it does so **through ActiveRecord only**: model
definitions, ActiveQuery reads, the model's typed ``update_all``, and
``Model.transaction()``. Schema creation is a deployment declaration, not
runtime execution. The invariants:

* no statement text and no backend handle in the package: no ``to_sql``,
  no ``execute``, no ``dialect`` / ``introspector`` / ``transaction_manager``,
  and no import of the execution options;
* module-level functions exist only in ``schema.py``, where named queries are
  the registration primitives;
* no global state, and only stdlib, ActiveRecord and the package itself are
  imported;
* the sync and async tracks never import each other and expose the same methods;
* ``task_space`` never reaches for the storage package: the dependency points
  one way.
"""

from __future__ import annotations

import ast
import inspect
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from rhosocial.agentplane.models.task_space import (
    AsyncDatabaseTaskManager,
    AsyncTaskQueueHistory,
    AsyncTaskQueueStorageModule,
    DatabaseTaskManager,
    TaskQueueHistory,
    TaskQueueStorageModule,
)

ROOT = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane"
PACKAGE = ROOT / "models" / "task_space"
CONTRACT = ROOT / "task_space"

#: Only these roots may be imported.
ALLOWED_EXTERNAL = frozenset({"rhosocial"})
FORBIDDEN_MODULES = ("fastapi", "flask", "mcp", "httpx", "starlette", "sqlalchemy")

#: The execution seam: statements are rendered and run by the deployment path,
#: never by this package.
FORBIDDEN_IMPORTS = ("rhosocial.activerecord.backend.options",)

#: Attribute names that mean "I am holding the backend or the SQL".
FORBIDDEN_ATTRIBUTES = frozenset({"dialect", "introspector", "transaction_manager"})

#: Call names that mean "I am writing or running a statement".
FORBIDDEN_CALLS = frozenset({"to_sql", "execute", "executescript", "execute_statement"})

#: The one module allowed to declare named queries (registration primitives).
NAMED_QUERY_MODULE = "schema.py"

#: Methods that return a scope: a context manager on both tracks, never a
#: coroutine, so their ``kind`` is "sync" on both sides by design.
SCOPE_FACTORIES = frozenset({"connection"})


def _modules() -> list[Path]:
    modules = sorted(PACKAGE.rglob("*.py"))
    assert modules, "the task_space_storage package has no modules"
    return modules


def _trees() -> Iterator[tuple[Path, ast.Module]]:
    for path in _modules():
        yield path, ast.parse(path.read_text(encoding="utf-8"))


def test_the_storage_package_holds_no_global_state() -> None:
    for path, tree in _trees():
        for node in ast.walk(tree):
            assert not isinstance(node, ast.Global), f"{path}:{node.lineno}: global"
            assert not isinstance(node, ast.Nonlocal), f"{path}:{node.lineno}: nonlocal"


def test_only_the_named_query_module_declares_module_functions() -> None:
    for path, tree in _trees():
        if path.name == NAMED_QUERY_MODULE:
            continue
        for node in tree.body:
            assert not isinstance(
                node, (ast.FunctionDef, ast.AsyncFunctionDef)
            ), f"{path}: module-level function {node.name}"


def test_the_storage_package_writes_no_statement_text() -> None:
    """No rendered statement and no backend handle: the package is ORM-only."""
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute):
                assert (
                    node.attr not in FORBIDDEN_ATTRIBUTES
                ), f"{path}:{node.lineno}: reaches for the backend ({node.attr})"
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                assert (
                    node.func.attr not in FORBIDDEN_CALLS
                ), f"{path}:{node.lineno}: runs or renders a statement ({node.func.attr})"


def test_the_storage_package_does_not_import_the_execution_seam() -> None:
    for path, tree in _trees():
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(
                    FORBIDDEN_IMPORTS
                ), f"{path}: imports {node.module!r}"
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(
                        FORBIDDEN_IMPORTS
                    ), f"{path}: imports {alias.name!r}"


def test_the_storage_package_imports_only_stdlib_activerecord_and_itself() -> None:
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


def test_the_contract_package_never_reaches_for_the_storage_package() -> None:
    """The dependency points one way: contracts stay dependency-free."""
    referencing = [
        path
        for path in CONTRACT.rglob("*.py")
        if "task_space_storage" in path.read_text(encoding="utf-8")
    ]
    assert not referencing, f"task_space references the storage package: {referencing}"


def test_the_storage_tracks_are_paired() -> None:
    pairs = (
        (TaskQueueStorageModule, AsyncTaskQueueStorageModule),
        (TaskQueueHistory, AsyncTaskQueueHistory),
        (DatabaseTaskManager, AsyncDatabaseTaskManager),
    )
    for sync_cls, async_cls in pairs:
        sync_api = _public_api(sync_cls)
        async_api = _public_api(async_cls)
        assert (
            sync_api.keys() == async_api.keys()
        ), f"{sync_cls.__name__} / {async_cls.__name__} method names differ"
        for name, kind in sync_api.items():
            if kind == "property":
                assert async_api[name] == "property", f"{async_cls.__name__}.{name}"
            elif name in SCOPE_FACTORIES:
                # A pool scope is a context manager on both tracks, so neither
                # method is a coroutine; the scope it returns is what differs.
                assert async_api[name] == "sync", f"{async_cls.__name__}.{name}"
            else:
                assert kind == "sync", f"{sync_cls.__name__}.{name} must be def"
                assert async_api[name] == "async", f"{async_cls.__name__}.{name} must be async def"


def _public_api(cls: type[Any]) -> dict[str, str]:
    api: dict[str, str] = {}
    for name, value in cls.__dict__.items():
        if name.startswith("_"):
            continue
        if isinstance(value, (classmethod, staticmethod)):
            value = value.__func__
        if isinstance(value, property):
            api[name] = "property"
        elif inspect.isfunction(value):
            api[name] = "async" if inspect.iscoroutinefunction(value) else "sync"
    return api
