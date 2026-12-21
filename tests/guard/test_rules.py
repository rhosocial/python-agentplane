# tests/guard/test_rules.py
from __future__ import annotations

from pathlib import Path

import pytest

from rhosocial.agentplane import ActionSpec, FieldSpec, mapping_input
from rhosocial.agentplane.controller.async_ import AsyncController
from rhosocial.agentplane.controller.sync import Controller
from rhosocial.agentplane.guard import (
    assert_action_signature,
    assert_action_specs,
    assert_core_is_protocol_free,
    assert_domain_packages_do_not_import_providers,
    assert_environment_is_quarantined,
    assert_identity_not_action_input,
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


# --- C3: caller identity is not an Action input -------------------------------


def _input_spec(model: type) -> ActionSpec:
    return ActionSpec(id="admin.read", action=ReadAction(), track="sync", input=model)


def test_caller_identity_as_action_input_is_rejected() -> None:
    model = mapping_input("CallerInput", (FieldSpec("user_id", "string"),))

    with pytest.raises(AssertionError, match=r"admin\.read.*user_id"):
        assert_identity_not_action_input([_input_spec(model)])


@pytest.mark.parametrize(
    "field",
    ["user_id", "tenant_id", "actor", "principal", "subject", "caller_id", "actor_user_id"],
)
def test_the_identity_field_variants_are_all_rejected(field: str) -> None:
    model = mapping_input("CallerInput", (FieldSpec(field),))

    with pytest.raises(AssertionError, match=field):
        assert_identity_not_action_input([_input_spec(model)])


def test_a_non_identity_input_is_accepted() -> None:
    model = mapping_input(
        "FilterInput",
        (
            FieldSpec("status"),
            FieldSpec("expense_id"),
            FieldSpec("email_subject"),
            FieldSpec("user_agent"),
        ),
    )

    assert_identity_not_action_input([_input_spec(model)])


def test_a_declared_identity_target_is_accepted() -> None:
    model = mapping_input(
        "TargetInput",
        (FieldSpec("user_id", "string", identity="target"),),
    )

    assert_identity_not_action_input([_input_spec(model)])


def test_an_unmarked_identity_field_beside_a_target_is_rejected() -> None:
    model = mapping_input(
        "MixedInput",
        (FieldSpec("user_id", "string", identity="target"), FieldSpec("actor")),
    )

    with pytest.raises(AssertionError, match=r"admin\.read.*actor"):
        assert_identity_not_action_input([_input_spec(model)])


def test_a_pydantic_target_field_is_accepted() -> None:
    pydantic = pytest.importorskip("pydantic")
    from rhosocial.agentplane.extras.pydantic import PydanticInput
    from rhosocial.agentplane.inputs import IDENTITY_ROLE_KEY, IDENTITY_ROLE_TARGET

    class TargetInput(PydanticInput):
        user_id: str = pydantic.Field(json_schema_extra={IDENTITY_ROLE_KEY: IDENTITY_ROLE_TARGET})

    assert_identity_not_action_input([_input_spec(TargetInput)])


def test_the_framework_fixture_has_no_caller_identity_input() -> None:
    assert_identity_not_action_input([mounted.spec for mounted in sync_application().actions])


# --- C10/P2: domain packages do not import provider packages ------------------


def _write(root: Path, relative: str, source: str = "") -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(source, encoding="utf-8")


def _domain_tree(tmp_path: Path, import_line: str) -> Path:
    root = tmp_path / "src"
    _write(root, "domain/__init__.py")
    _write(root, "domain/service.py", import_line)
    _write(root, "provider/__init__.py")
    _write(root, "provider/api.py", "class Client: ...\n")
    return root


def test_a_domain_importing_a_provider_is_rejected(tmp_path: Path) -> None:
    root = _domain_tree(tmp_path, "from provider.api import Client\n")

    with pytest.raises(AssertionError, match=r"domain.*provider"):
        assert_domain_packages_do_not_import_providers(
            root, domain_packages={"domain"}, provider_packages={"provider"}
        )


def test_a_relative_import_resolving_to_a_provider_is_rejected(tmp_path: Path) -> None:
    root = _domain_tree(tmp_path, "from ..provider import api\n")

    with pytest.raises(AssertionError, match=r"provider"):
        assert_domain_packages_do_not_import_providers(
            root, domain_packages={"domain"}, provider_packages={"provider"}
        )


def test_a_relative_from_import_of_a_provider_is_rejected(tmp_path: Path) -> None:
    root = _domain_tree(tmp_path, "from .. import provider\n")

    with pytest.raises(AssertionError, match=r"provider"):
        assert_domain_packages_do_not_import_providers(
            root, domain_packages={"domain"}, provider_packages={"provider"}
        )


def test_a_domain_importing_only_in_process_libraries_is_accepted(tmp_path: Path) -> None:
    root = tmp_path / "src"
    _write(root, "domain/__init__.py")
    _write(root, "domain/service.py", "import lib.core\nfrom lib import helper\n")
    _write(root, "lib/__init__.py")
    _write(root, "lib/core.py")
    _write(root, "lib/helper.py")

    assert_domain_packages_do_not_import_providers(
        root, domain_packages={"domain"}, provider_packages={"provider"}
    )


def test_provider_names_match_at_a_dot_boundary(tmp_path: Path) -> None:
    root = tmp_path / "src"
    _write(root, "domain/__init__.py")
    _write(root, "domain/service.py", "import provider_extra\n")
    _write(root, "provider_extra.py")

    assert_domain_packages_do_not_import_providers(
        root, domain_packages={"domain"}, provider_packages={"provider"}
    )


def test_environments_build_output_and_generated_files_are_ignored(tmp_path: Path) -> None:
    root = tmp_path / "src"
    _write(root, "domain/__init__.py")
    _write(root, "domain/service.py", "import json\n")
    _write(root, ".venv3.15/lib/domain/bad.py", "import provider\n")
    _write(root, "venv/lib/domain/bad.py", "import provider\n")
    _write(root, "build/domain/bad.py", "import provider\n")
    _write(root, "domain/model_pb2.py", "import provider\n")

    assert_domain_packages_do_not_import_providers(
        root, domain_packages={"domain"}, provider_packages={"provider"}
    )
