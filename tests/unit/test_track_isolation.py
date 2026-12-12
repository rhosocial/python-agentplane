# tests/unit/test_track_isolation.py
from __future__ import annotations

import ast
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane"


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def test_sync_files_do_not_import_async_track() -> None:
    for path in PACKAGE.rglob("sync.py"):
        modules = _imported_modules(path)
        assert not any("async_" in name for name in modules), (path, modules)


def test_async_files_do_not_import_sync_track() -> None:
    for path in PACKAGE.rglob("async_.py"):
        modules = _imported_modules(path)
        assert not any(name.endswith("sync") or ".sync" in name for name in modules), (
            path,
            modules,
        )


CLI_ASYNC = PACKAGE / "shell" / "cli" / "async_.py"


def test_no_cross_track_bridges() -> None:
    forbidden = ("to_thread", "run_in_executor", "asgiref")
    for path in PACKAGE.rglob("*.py"):
        if "guard" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, (path, token)
        if path != CLI_ASYNC:
            assert "asyncio.run" not in text, path


def test_cli_adapters_do_not_cross_import() -> None:
    sync_modules = _imported_modules(PACKAGE / "shell" / "cli" / "sync.py")
    assert not any("async_" in name for name in sync_modules)
    async_modules = _imported_modules(PACKAGE / "shell" / "cli" / "async_.py")
    assert not any(name.endswith("sync") or ".sync" in name for name in async_modules)


def test_rest_adapters_do_not_cross_import() -> None:
    flask_modules = _imported_modules(PACKAGE / "shell" / "rest" / "flask.py")
    assert not any("fastapi" in name or "starlette" in name for name in flask_modules)
    fastapi_modules = _imported_modules(PACKAGE / "shell" / "rest" / "fastapi.py")
    assert not any("flask" in name for name in fastapi_modules)


def test_feature_packages_do_not_cross_import() -> None:
    for path in (PACKAGE / "features" / "sync").rglob("*.py"):
        modules = _imported_modules(path)
        assert not any("features.async_" in name for name in modules), (path, modules)
    for path in (PACKAGE / "features" / "async_").rglob("*.py"):
        modules = _imported_modules(path)
        assert not any("features.sync" in name for name in modules), (path, modules)
