# tests/unit/test_track_isolation.py
"""Track isolation is enforced by the shipped guard; this test exercises it.

The framework's own tree must satisfy the same primitives an application gets
from ``rhosocial.agentplane.guard``, so a regression here means the distributed
guard has drifted from what the framework itself relies on.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from rhosocial.agentplane.guard import (
    assert_core_is_protocol_free,
    assert_no_bridges,
    assert_track_isolation,
)

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane"


def test_framework_satisfies_track_isolation() -> None:
    assert_track_isolation(PACKAGE)


def test_framework_has_no_cross_track_bridges() -> None:
    assert_no_bridges(PACKAGE)


def test_neutral_core_imports_no_protocol_kernel() -> None:
    assert_core_is_protocol_free(PACKAGE)


def test_guard_rejects_a_bridge_outside_the_async_entry_points(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    (package / "shell" / "cli").mkdir(parents=True)
    (package / "shell" / "rest").mkdir(parents=True)
    (package / "features" / "sync").mkdir(parents=True)
    (package / "features" / "async_").mkdir(parents=True)
    (package / "shell" / "rest" / "flask.py").write_text("", encoding="utf-8")
    (package / "shell" / "rest" / "fastapi.py").write_text("", encoding="utf-8")
    (package / "shell" / "cli" / "sync.py").write_text("", encoding="utf-8")
    (package / "shell" / "cli" / "async_.py").write_text("import asyncio\n", encoding="utf-8")
    (package / "module.py").write_text("import asyncio\nasyncio.run(None)\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        assert_no_bridges(package)
