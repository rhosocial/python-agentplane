# tests/unit/test_unsupported_surface.py
"""E2: absence is explicit -- bound, or an ``unsupported_surface`` answer.

Every action reachable on one surface is registered on the others too.  An
unbound call therefore answers the same semantic code everywhere instead of
being a 404 / unknown tool / unknown command.
"""

from __future__ import annotations

import io
import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from rhosocial.agentplane import ActionSpec, McpBinding, RestBinding
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.shell.cli.async_ import AsyncCliShell
from rhosocial.agentplane.shell.cli.sync import CliShell
from rhosocial.agentplane.surfaces.async_ import abare_surface
from rhosocial.agentplane.surfaces.contract import mcp_stub_tool, surface_token
from rhosocial.agentplane.surfaces.sync import bare_surface


class _Input:
    def __init__(self, value: str) -> None:
        self.value = value

    @classmethod
    def from_protocol_data(cls, raw: dict) -> _Input:
        return cls(str(raw.get("value", "")))

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "properties": {"value": {"type": "string"}},
        }


class _Echo(AsyncAction):
    async def run(self, ctx):
        return {"value": getattr(ctx.input, "value", None)}


def _spec(**overrides) -> ActionSpec:
    base = {
        "id": "demo.read",
        "action": _Echo(),
        "track": "async",
        "input": _Input,
        "credential": "none",
        "rest": RestBinding(path="/demo", method="POST"),
    }
    base.update(overrides)
    return ActionSpec(**base)


def _application(*specs: ActionSpec) -> AsyncApplication:
    return AsyncApplication(
        title="contracts",
        settings=None,
        container=AsyncContainer(),
        actions=tuple(AsyncMountedAction(spec=spec, surface="api") for spec in specs),
        surfaces={"api": abare_surface("api")},
    )


# --- the manifest is the documentation ---------------------------------------


def test_the_manifest_states_every_surface() -> None:
    contract = _application(_spec()).surface_manifest().action("demo.read")

    assert contract is not None
    assert contract.bound("rest")
    for surface in ("cli", "mcp", "web"):
        assert not contract.bound(surface)
        binding = contract.binding(surface)
        assert binding is not None and binding.stub
    assert contract.binding("mcp").entry == mcp_stub_tool("demo.read")


def test_the_manifest_document_is_plain_data() -> None:
    document = _application(_spec()).surface_manifest().as_dict()

    assert document["demo.read"]["rest"] == "bound: POST /demo"
    assert document["demo.read"]["mcp"] == "unsupported: unsupported__demo_read"
    assert json.loads(json.dumps(document)) == document


def test_an_action_without_any_binding_is_not_exposed() -> None:
    idle = ActionSpec(id="idle", action=_Echo(), track="async", credential="none")

    assert _application(idle).surface_manifest().action("idle") is None


# --- one shell at a time -----------------------------------------------------


def test_the_bound_rest_route_is_unchanged() -> None:
    app = FastAPI()
    _application(_spec()).mount_rest(app, probes=False)

    response = TestClient(app).post("/demo", json={"value": "x"})

    assert response.status_code == 200
    assert response.json() == {"value": "x"}


def test_an_unbound_rest_route_returns_the_unsupported_envelope() -> None:
    app = FastAPI()
    _application(_spec(rest=None, mcp=McpBinding(tool="demo_read"))).mount_rest(app, probes=False)

    response = TestClient(app).post(
        f"/_agentplane/unsupported/rest/{surface_token('demo.read')}", json={}
    )

    assert response.status_code == 501
    error = response.json()["error"]
    assert error["code"] == "unsupported_surface"
    assert error["details"] == {"action": "demo.read", "surface": "rest"}


async def test_an_unbound_mcp_tool_call_returns_the_same_code() -> None:
    server = MCPServer("contracts")
    _application(_spec()).mount_mcp(server)
    tool = server._tool_manager.get_tool(mcp_stub_tool("demo.read"))

    assert tool is not None
    with pytest.raises(ToolError) as caught:
        await tool.fn()

    assert "unsupported_surface" in str(caught.value)


def test_an_unbound_cli_command_reports_it() -> None:
    err = io.StringIO()
    shell = AsyncCliShell(prog="contracts", out=io.StringIO(), err=err)
    _application(_spec()).mount_async_cli(shell)

    code = shell.execute(["unsupported", surface_token("demo.read"), "--json"])

    assert code == 8
    error = json.loads(err.getvalue())["error"]
    assert error["code"] == "unsupported_surface"
    assert error["details"] == {"action": "demo.read", "surface": "cli"}


def test_an_unbound_web_route_returns_the_same_code() -> None:
    app = FastAPI()
    _application(_spec()).mount_web(app)

    response = TestClient(app).get(f"/_agentplane/unsupported/web/{surface_token('demo.read')}")

    assert response.status_code == 501
    assert "unsupported_surface" in response.text


# --- the sync shells carry the same contract ---------------------------------


class _SyncEcho(Action):
    def run(self, ctx):
        return {"value": None}


def _sync_application() -> Application:
    spec = ActionSpec(
        id="demo.sync",
        action=_SyncEcho(),
        track="sync",
        credential="none",
        mcp=McpBinding(tool="demo_sync"),
    )
    return Application(
        title="contracts",
        settings=None,
        container=Container(),
        actions=(MountedAction(spec=spec, surface="api"),),
        surfaces={"api": bare_surface("api")},
    )


def test_an_unbound_flask_rest_route_returns_the_unsupported_envelope() -> None:
    app = Flask(__name__)
    _sync_application().mount_rest(app, probes=False)

    response = app.test_client().post(
        f"/_agentplane/unsupported/rest/{surface_token('demo.sync')}", json={}
    )

    assert response.status_code == 501
    assert response.get_json()["error"]["code"] == "unsupported_surface"


def test_an_unbound_sync_cli_command_reports_it() -> None:
    err = io.StringIO()
    shell = CliShell(prog="contracts", out=io.StringIO(), err=err)
    _sync_application().mount_cli(shell)

    code = shell.execute(["unsupported", surface_token("demo.sync"), "--json"])

    assert code == 8
    assert json.loads(err.getvalue())["error"]["code"] == "unsupported_surface"
