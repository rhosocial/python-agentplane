# tests/unit/test_action_projection.py
"""E5/T9: REST OpenAPI and MCP tools are two projections of one ActionSpec.

The REST shell takes a ``Request`` and returns a ``Response``, so FastAPI can
infer neither the body nor the answer; both are generated from the spec
(``openapi_extra``).  The MCP shell generates the tool schema from the same
spec.  This module regenerates both projections from one action set and checks
that they agree on the actions, the input, and the output.
"""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from mcp.server.mcpserver import MCPServer

from rhosocial.agentplane import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.surfaces.async_ import abare_surface
from rhosocial.agentplane.surfaces.projection import input_schema, output_schema


class _EchoInput:
    def __init__(self, value: str) -> None:
        self.value = value

    @classmethod
    def from_protocol_data(cls, raw: dict) -> _EchoInput:
        return cls(str(raw["value"]))

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["value"],
            "properties": {"value": {"type": "string", "description": "what to echo"}},
        }


class _EchoOutput:
    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["echo"],
            "properties": {"echo": {"type": "string"}},
        }


class _Echo(AsyncAction):
    async def run(self, ctx):
        return {"echo": ctx.input.value}


def _spec(
    action_id: str,
    *,
    rest_path: str | None,
    tool: str | None,
) -> ActionSpec:
    return ActionSpec(
        id=action_id,
        action=_Echo(),
        track="async",
        summary=f"Echo for {action_id}",
        input=_EchoInput,
        output=_EchoOutput,
        credential="none",
        rest=RestBinding(path=rest_path, method="POST") if rest_path else None,
        mcp=McpBinding(tool=tool) if tool else None,
    )


def _application(*specs: ActionSpec) -> AsyncApplication:
    return AsyncApplication(
        title="projection",
        settings=None,
        container=AsyncContainer(),
        actions=tuple(AsyncMountedAction(spec=spec, surface="api") for spec in specs),
        surfaces={"api": abare_surface("api")},
    )


def _rest_app(*specs: ActionSpec) -> FastAPI:
    app = FastAPI()
    _application(*specs).mount_rest(app, probes=False)
    return app


def _mcp_server(*specs: ActionSpec) -> MCPServer:
    server = MCPServer("projection")
    _application(*specs).mount_mcp(server)
    return server


def _openapi_operations(app: FastAPI) -> dict[str, dict[str, Any]]:
    operations: dict[str, dict[str, Any]] = {}
    for methods in app.openapi()["paths"].values():
        for operation in methods.values():
            action_id = operation.get("x-agentplane-action")
            if action_id is not None:
                operations[action_id] = operation
    return operations


def _mcp_tools(server: MCPServer) -> dict[str, Any]:
    return {
        tool.meta["agentplane_action"]: tool
        for tool in server._tool_manager._tools.values()
        if tool.meta and "agentplane_action" in tool.meta
    }


def _mixed_specs() -> tuple[ActionSpec, ...]:
    return (
        _spec("echo.dual", rest_path="/echo", tool="echo_dual"),
        _spec("echo.rest", rest_path="/echo/rest", tool=None),
        _spec("echo.mcp", rest_path=None, tool="echo_mcp"),
    )


def test_both_projections_describe_the_same_actions() -> None:
    specs = _mixed_specs()

    openapi_ids = set(_openapi_operations(_rest_app(*specs)))
    tool_ids = set(_mcp_tools(_mcp_server(*specs)))

    assert openapi_ids == tool_ids == {spec.id for spec in specs}


def test_a_dual_bound_action_projects_one_input_schema() -> None:
    spec = _spec("echo.dual", rest_path="/echo", tool="echo_dual")

    operation = _openapi_operations(_rest_app(spec))[spec.id]
    tool = _mcp_tools(_mcp_server(spec))[spec.id]

    rest_schema = operation["requestBody"]["content"]["application/json"]["schema"]
    assert rest_schema == tool.parameters == input_schema(spec)


def test_a_dual_bound_action_projects_one_output_schema() -> None:
    spec = _spec("echo.dual", rest_path="/echo", tool="echo_dual")

    operation = _openapi_operations(_rest_app(spec))[spec.id]
    tool = _mcp_tools(_mcp_server(spec))[spec.id]

    rest_schema = operation["responses"]["200"]["content"]["application/json"]["schema"]
    assert rest_schema == output_schema(spec)
    assert tool.meta["agentplane_output"] == output_schema(spec)


async def test_a_dual_bound_action_produces_the_same_v() -> None:
    spec = _spec("echo.dual", rest_path="/echo", tool="echo_dual")

    rest = TestClient(_rest_app(spec)).post("/echo", json={"value": "x"})
    tool = _mcp_tools(_mcp_server(spec))[spec.id]
    mcp = await tool.fn(value="x")

    assert rest.status_code == 200
    assert rest.json() == mcp == {"echo": "x"}
