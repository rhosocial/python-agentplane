# tests/unit/test_mcp_refusals.py
"""Every MCP error path speaks one shape: `isError` plus machine-readable data.

The SDK offers two channels and the shell uses both deliberately. A tool's
anticipated refusal is an ``isError`` result with ``structuredContent`` — never
a JSON-RPC exception, which a client library would report as a broken tool. A
resource read has no ``isError`` channel, so its refusal rides in the protocol
error's ``data``. Both carry the same object, and the two refusals the SDK
answers itself (an unknown tool name, arguments that fail the input schema) are
answered here in that shape rather than as the SDK's text-only result.
"""

from __future__ import annotations

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import UnexpectedToolError
from mcp.shared.exceptions import MCPError

from rhosocial.agentplane import (
    ActionSpec,
    AsyncApplication,
    AsyncMountedAction,
    ErrorFamily,
    FieldSpec,
    McpBinding,
    Refusal,
    StateConflict,
    ValidationError,
    mapping_input,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.shell.mcp.refusals import McpRefusal
from rhosocial.agentplane.surfaces.async_ import abare_surface

NumberInput = mapping_input("NumberInput", (FieldSpec("count", "integer", required=True),))


class _CountTo(AsyncAction):
    """One action whose refusals are the point: a conflict, a crash, or a value."""

    async def run(self, ctx):
        if ctx.input.count == 0:
            raise StateConflict(
                "the plan changed",
                details={"plan_hash": "abc", "changed": ["notes.title"]},
            )
        if ctx.input.count < 0:
            raise RuntimeError("a real defect")
        return {"count": ctx.input.count}


def _app(*, input_model: object = NumberInput, tool: str = "count") -> AsyncApplication:
    spec = ActionSpec(
        id="count",
        action=_CountTo(),
        track="async",
        input=input_model,  # type: ignore[arg-type]
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool=tool, read_only_hint=True),
    )
    return AsyncApplication(
        title="test",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
        surfaces={"mcp": abare_surface("mcp")},
    )


def _server(**kwargs: object) -> MCPServer:
    server = MCPServer("test")
    _app(**kwargs).mount_mcp(server)  # type: ignore[arg-type]
    return server


async def test_a_refused_action_is_an_iserror_result_with_structured_content() -> None:
    server = _server()

    result = await server.call_tool("count", {"count": 0})

    assert result.is_error is True
    assert result.structured_content == {
        "code": "conflict",
        "family": "conflict",
        "message": "the plan changed",
        "details": {"plan_hash": "abc", "changed": ["notes.title"]},
    }
    # One human sentence, for the client that only prints text.
    assert [block.text for block in result.content] == ["conflict: the plan changed"]


async def test_a_successful_call_is_untouched_by_the_refusal_path() -> None:
    result = await _server().call_tool("count", {"count": 7})

    assert result.is_error is False
    assert result.structured_content is None


async def test_an_unknown_tool_is_a_structured_not_found() -> None:
    """The SDK raises this before any tool body runs, so it has to be answered
    where the SDK would otherwise produce text and nothing else."""
    result = await _server().call_tool("drop_everything", {})

    assert result.is_error is True
    assert result.structured_content["code"] == "unknown_tool"
    assert result.structured_content["family"] == "not_found"
    assert result.structured_content["details"] == {"tool": "drop_everything"}


async def test_arguments_that_miss_the_schema_name_the_fields_only() -> None:
    result = await _server().call_tool("count", {"count": {"nested": "object"}})

    assert result.is_error is True
    payload = result.structured_content
    assert payload["code"] == "validation_error"
    assert payload["family"] == "validation"
    assert payload["details"] == {"tool": "count", "fields": ["count"]}
    # The rejected value is the caller's data and never travels back.
    assert "nested" not in str(payload)


async def test_a_crash_stays_a_crash() -> None:
    """An unanticipated exception must not be dressed up as a refusal: the SDK
    logs its traceback and withholds its text, and that is unchanged."""
    with pytest.raises(UnexpectedToolError):
        await _server().call_tool("count", {"count": -1})


async def test_the_management_layer_is_installed_once() -> None:
    server = _server()
    first = server._tool_manager

    _app().mount_mcp(server)

    assert server._tool_manager is first, "a second mount must not nest managers"


def test_a_tool_refusal_projects_an_app_defined_code() -> None:
    """Nothing here knows ``plan_hash_mismatch``; the class decides its family."""

    class PlanHashMismatch(StateConflict):
        code = "plan_hash_mismatch"

    result = McpRefusal.tool_result(PlanHashMismatch("stale plan"))

    assert result.structured_content["code"] == "plan_hash_mismatch"
    assert result.structured_content["family"] == "conflict"
    assert result.content[0].text == "plan_hash_mismatch: stale plan"


def test_a_resource_refusal_maps_not_found_to_invalid_params() -> None:
    """A JSON-RPC code stays in the SDK's vocabulary; the family says the rest."""
    error = McpRefusal.protocol_error(
        Refusal.of_text("not_found", ErrorFamily.NOT_FOUND, "no such run"),
        uri="tracker://runs/9",
    )

    assert isinstance(error, MCPError)
    assert error.code == -32602
    assert error.data["family"] == "not_found"
    assert error.data["uri"] == "tracker://runs/9"


async def test_a_resource_refusal_keeps_the_internal_code_for_everything_else() -> None:
    error = McpRefusal.resource_error(
        ValidationError("bad uri", details={"uri": "tracker://runs/"}),
        "tracker://runs/",
    )

    assert error.code == -32603
    assert error.data["code"] == "validation_error"
