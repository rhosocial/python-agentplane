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
    assert_environment_is_quarantined,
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
    assert_environment_is_quarantined(PACKAGE)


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


def test_an_environment_read_outside_deploy_is_rejected(tmp_path: Path) -> None:
    package = tmp_path / "pkg"
    package.mkdir()
    (package / "settings.py").write_text(
        "import os\nPORT = os.environ.get('PORT')\n", encoding="utf-8"
    )
    with pytest.raises(AssertionError, match="environment"):
        assert_environment_is_quarantined(package)

    (package / "deploy").mkdir()
    (package / "settings.py").unlink()
    (package / "deploy" / "settings.py").write_text(
        "import os\nPORT = os.environ.get('PORT')\n", encoding="utf-8"
    )
    assert_environment_is_quarantined(package)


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


def test_typed_io_guard_accepts_the_scenario_specs() -> None:
    from rhosocial.agentplane.guard import assert_typed_action_io

    assert_typed_action_io([mounted.spec for mounted in sync_application().actions])


def test_typed_io_guard_rejects_a_loose_input() -> None:
    from rhosocial.agentplane import ActionSpec
    from rhosocial.agentplane.action.sync import Action
    from rhosocial.agentplane.guard import assert_typed_action_io

    class Noop(Action):
        def run(self, ctx):
            return None

    class NotAModel:
        pass

    spec = ActionSpec(id="x", action=Noop(), track="sync", input=NotAModel)
    with pytest.raises(AssertionError):
        assert_typed_action_io([spec])


def test_validation_must_live_in_a_model(tmp_path: Path) -> None:
    from rhosocial.agentplane.guard import assert_validation_lives_in_models

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "controller.py").write_text(
        "class Controller:\n" "    def from_protocol_data(self, raw):\n" "        return raw\n",
        encoding="utf-8",
    )
    with pytest.raises(AssertionError):
        assert_validation_lives_in_models(package)


def test_validation_in_a_full_model_is_accepted(tmp_path: Path) -> None:
    from rhosocial.agentplane.guard import assert_validation_lives_in_models

    package = tmp_path / "pkg"
    package.mkdir()
    (package / "inputs.py").write_text(
        "class GoodInput:\n"
        "    @classmethod\n"
        "    def from_protocol_data(cls, raw):\n"
        "        return cls()\n"
        "    @classmethod\n"
        "    def protocol_schema(cls):\n"
        "        return {'type': 'object'}\n",
        encoding="utf-8",
    )
    assert_validation_lives_in_models(package)
