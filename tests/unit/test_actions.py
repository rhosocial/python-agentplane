# tests/unit/test_actions.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import (
    ActionSpec,
    CliBinding,
    McpBinding,
    RestBinding,
    ValidationError,
)


class _Action:
    def run(self, ctx):
        return "ok"


def _spec(**overrides) -> ActionSpec:
    base = {"id": "list", "action": _Action(), "track": "sync"}
    base.update(overrides)
    return ActionSpec(**base)


def test_valid_read_spec() -> None:
    spec = _spec(
        scopes=frozenset({"agentplane.runs:read"}),
        effect="read",
        rest=RestBinding(path="/runs", method="GET"),
    )
    assert spec.is_idempotent is True
    assert spec.as_dict()["rest"]["path"] == "/runs"


def test_empty_id_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(id=" ")


def test_action_without_run_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(action=object())


def test_invalid_track_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(track="both")


def test_write_requires_explicit_idempotent() -> None:
    with pytest.raises(ValidationError):
        _spec(effect="write")
    spec = _spec(effect="write", idempotent=False)
    assert spec.is_idempotent is False


def test_anonymous_with_scopes_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(credential="none", scopes=frozenset({"agentplane.runs:read"}))


def test_malformed_scope_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(scopes=frozenset({"runs-read"}))


def test_binding_outside_surfaces_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(surfaces=frozenset({"cli"}), rest=RestBinding(path="/runs"))


def test_bad_mcp_tool_name_rejected() -> None:
    with pytest.raises(ValidationError):
        _spec(mcp=McpBinding(tool="runs list"))


def test_cli_binding_requires_command() -> None:
    with pytest.raises(ValidationError):
        _spec(cli=CliBinding(command=()))


def test_cli_binding_carries_an_optional_renderer() -> None:
    binding = CliBinding(command=("status",), render=lambda payload: "human")
    assert binding.render is not None
    assert binding.render({"x": 1}) == "human"
    assert CliBinding(command=("status",)).render is None
