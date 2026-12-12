# tests/guard/test_rules.py
from __future__ import annotations

from pathlib import Path

import pytest

from rhosocial.agentplane.controller.async_ import AsyncController
from rhosocial.agentplane.controller.sync import Controller
from rhosocial.agentplane.guard import (
    assert_action_signature,
    assert_action_specs,
    assert_core_is_protocol_free,
    assert_no_action_methods,
    assert_no_bridges,
    assert_no_mutable_instance_state,
    assert_surface_mandatory,
    assert_track_isolation,
)

from ..scenarios.support import (
    AsyncReadAction,
    AsyncStrictAction,
    ReadAction,
    StrictAction,
    sync_application,
)

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "rhosocial" / "agentplane"


def test_framework_architecture_is_clean() -> None:
    assert_no_action_methods(PACKAGE)
    assert_track_isolation(PACKAGE)
    assert_no_bridges(PACKAGE)
    assert_core_is_protocol_free(PACKAGE)


def test_controllers_require_surface() -> None:
    assert_surface_mandatory(Controller, AsyncController)


def test_action_shape() -> None:
    assert_action_signature(ReadAction, AsyncReadAction, StrictAction, AsyncStrictAction)
    assert_no_mutable_instance_state(ReadAction, AsyncReadAction, StrictAction, AsyncStrictAction)


def test_action_specs_are_collision_free() -> None:
    assert_action_specs([mounted.spec for mounted in sync_application().actions])


class _BadState:
    def run(self, ctx):
        self.changed = True


class _BadController:
    def run(self, action_id, ctx, surface=None):
        return None


class _BadAction:
    def run(self, ctx, extra):
        return None


def test_mutable_state_is_rejected() -> None:
    with pytest.raises(AssertionError):
        assert_no_mutable_instance_state(_BadState)


def test_defaulted_surface_is_rejected() -> None:
    with pytest.raises(AssertionError):
        assert_surface_mandatory(_BadController)


def test_bad_action_signature_is_rejected() -> None:
    with pytest.raises(AssertionError):
        assert_action_signature(_BadAction)


def test_action_method_convention_is_rejected(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "module.py").write_text(
        "class Controller:\n    def action_list(self, ctx): ...\n", encoding="utf-8"
    )
    with pytest.raises(AssertionError):
        assert_no_action_methods(package)


def test_bridge_is_rejected(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "module.py").write_text("import asyncio\nasyncio.run(None)\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        assert_no_bridges(package)


def test_protocol_import_in_core_is_rejected(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "errors.py").write_text("import fastapi\n", encoding="utf-8")
    with pytest.raises(AssertionError):
        assert_core_is_protocol_free(package)


def test_duplicate_rest_route_is_rejected() -> None:
    specs = [mounted.spec for mounted in sync_application().actions]
    with pytest.raises(AssertionError):
        assert_action_specs([specs[0], specs[1], specs[1]])
