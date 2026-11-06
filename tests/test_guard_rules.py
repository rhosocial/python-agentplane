# tests/test_guard_rules.py
"""Guard primitives on the demo double and on deliberate violations."""

from __future__ import annotations

from pathlib import Path

import pytest

from rhosocial.agentplane.guard import (
    BoundedOutputExceeded,
    Violation,
    assert_no_model_import,
    assert_no_unit_of_work,
    encode_bounded,
)
from tests import demo_app


def _source_tree() -> Path:
    import rhosocial.agentplane

    return Path(rhosocial.agentplane.__file__).parent.parent


def test_demo_source_is_clean() -> None:
    assert assert_no_unit_of_work([Path(demo_app.__file__)]) == []
    assert assert_no_model_import([Path(demo_app.__file__)]) == []


def test_uow_vocabulary_is_caught(tmp_path: Path) -> None:
    (tmp_path / "bad.py").write_text(
        "def f(db):\n    with db.transaction():\n        pass\n",
        encoding="utf-8",
    )
    with pytest.raises(Exception) as ei:
        assert_no_unit_of_work([tmp_path])
    text = str(ei.value)
    assert "no_unit_of_work" in text and "transaction" in text


def test_model_import_is_caught_in_adapter_layers(tmp_path: Path) -> None:
    adapters = tmp_path / "adapters"
    adapters.mkdir()
    (adapters / "route.py").write_text(
        "from app.models import User\nfrom . import views\n",
        encoding="utf-8",
    )
    (adapters / "clean.py").write_text("from ..controllers import flow\n", encoding="utf-8")
    with pytest.raises(Exception) as ei:
        assert_no_model_import([adapters])
    assert "no_model_import" in str(ei.value)
    # And the clean tree scans empty:
    clean = tmp_path / "adapters2"
    clean.mkdir()
    (clean / "route.py").write_text("from ..controllers import flow\n", encoding="utf-8")
    assert assert_no_model_import([clean]) == []


def test_bounded_output_enforces_the_ceiling() -> None:
    small = encode_bounded({"rows": [1, 2, 3]}, max_bytes=1000)
    assert small.startswith(b'{"rows"')
    big = {"rows": "x" * 5000}
    with pytest.raises(BoundedOutputExceeded) as ei:
        encode_bounded(big, max_bytes=100)
    assert ei.value.max_bytes == 100


def test_violation_renders_location() -> None:
    v = Violation(rule="x", path=Path("a.py"), line=7, snippet="call 'atomic'")
    assert str(v) == "x: a.py:7: call 'atomic'"


def test_framework_source_survives_its_own_guards() -> None:
    """The harvest's honesty check: the framework does not violate itself."""
    tree = _source_tree()  # src/rhosocial (namespace root)
    assert assert_no_unit_of_work([tree]) == []
    assert assert_no_model_import([tree]) == []
