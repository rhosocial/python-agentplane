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


def test_no_cross_track_bridges() -> None:
    forbidden = ("asyncio.run", "to_thread", "run_in_executor", "asgiref")
    for path in PACKAGE.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        for token in forbidden:
            assert token not in text, (path, token)
