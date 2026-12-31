# tests/unit/test_mcp_shell.py
from __future__ import annotations

import pytest
from mcp.server.mcpserver import MCPServer

from rhosocial.agentplane import (
    ActionSpec,
    McpBinding,
    ValidationError,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.surfaces.async_ import abare_surface


class _EchoInput:
    def __init__(self, value: str) -> None:
        self.value = value

    @classmethod
    def from_protocol_data(cls, raw: dict) -> _EchoInput:
        if "v" not in raw:
            raise ValidationError("v is required")
        return cls(str(raw["v"]))

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["v"],
            "properties": {"v": {"type": "string", "description": "value"}},
        }


class _Echo(AsyncAction):
    async def run(self, ctx):
        return {"v": ctx.input.value}


class _SensitiveInput:
    @classmethod
    def from_protocol_data(cls, raw: dict):
        return raw

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["secret"],
            "properties": {"secret": {"type": "string"}},
        }


class _OpenInput:
    @classmethod
    def from_protocol_data(cls, raw: dict):
        return dict(raw)

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["purpose"],
            "properties": {"purpose": {"type": "string"}},
            "additionalProperties": True,
        }


def _spec(*, tool: str = "echo", sensitive: frozenset[str] = frozenset()) -> ActionSpec:
    return ActionSpec(
        id="echo",
        action=_Echo(),
        track="async",
        input=_EchoInput,
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool=tool, read_only_hint=True, sensitive_fields=sensitive),
    )


def _app(spec: ActionSpec) -> AsyncApplication:
    return AsyncApplication(
        title="test",
        settings=None,
        container=object(),
        actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
        surfaces={"mcp": abare_surface("mcp")},
    )


def test_tool_description_comes_from_the_binding() -> None:
    server = MCPServer("test")
    spec = ActionSpec(
        id="echo",
        action=_Echo(),
        track="async",
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool="echo", description="full model-facing text"),
    )
    AsyncApplication(
        title="test",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
        surfaces={"mcp": abare_surface("mcp")},
    ).mount_mcp(server)
    tool = server._tool_manager.get_tool("echo")
    assert tool is not None
    assert tool.description == "full model-facing text"


async def test_tool_is_registered_with_protocol_schema() -> None:
    server = MCPServer("test")
    _app(_spec()).mount_mcp(server)
    tool = server._tool_manager.get_tool("echo")
    assert tool is not None
    assert tool.parameters["properties"]["v"]["type"] == "string"
    assert tool.parameters["required"] == ["v"]
    assert tool.annotations is not None
    assert tool.annotations.read_only_hint is True


async def test_tool_calls_through_action() -> None:
    server = MCPServer("test")
    _app(_spec()).mount_mcp(server)
    tool = server._tool_manager.get_tool("echo")
    assert tool is not None
    assert await tool.fn(v="x") == {"v": "x"}


async def test_additional_properties_reach_the_action() -> None:
    server = MCPServer("test")
    spec = ActionSpec(
        id="open",
        action=_Echo(),
        track="async",
        input=_OpenInput,
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool="open"),
    )
    _app(spec).mount_mcp(server)
    tool = server._tool_manager.get_tool("open")
    assert tool is not None

    arguments = tool.fn_metadata.validate_arguments({"purpose": "x", "card": "4111"})

    assert arguments == {"purpose": "x", "card": "4111"}


async def test_missing_input_becomes_a_structured_refusal() -> None:
    """A refusal is returned, not raised: the client keeps code, family, details."""
    server = MCPServer("test")
    _app(_spec()).mount_mcp(server)
    tool = server._tool_manager.get_tool("echo")
    assert tool is not None

    result = await tool.fn()

    assert result.is_error is True
    payload = result.structured_content
    assert payload["code"] == "validation_error"
    assert payload["family"] == "validation"
    assert payload["message"] == "v is required"
    assert payload["details"] == {}
    assert result.content[0].text == "validation_error: v is required"


def test_sensitive_required_field_is_refused() -> None:
    server = MCPServer("test")
    spec = ActionSpec(
        id="secret",
        action=_Echo(),
        track="async",
        input=_SensitiveInput,
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool="secret", sensitive_fields=frozenset({"secret"})),
    )
    with pytest.raises(ValidationError):
        _app(spec).mount_mcp(server)


def test_duplicate_tool_names_are_refused() -> None:
    server = MCPServer("test")
    spec = _spec()
    app = AsyncApplication(
        title="test",
        settings=None,
        container=object(),
        actions=(
            AsyncMountedAction(spec=spec, surface="mcp"),
            AsyncMountedAction(
                spec=ActionSpec(
                    id="other",
                    action=_Echo(),
                    track="async",
                    credential="none",
                    surfaces=frozenset({"mcp"}),
                    mcp=McpBinding(tool="echo"),
                ),
                surface="mcp",
            ),
        ),
        surfaces={"mcp": abare_surface("mcp")},
    )
    with pytest.raises(ValidationError):
        app.mount_mcp(server)
