# tests/unit/test_mcp_resource.py
"""MCP resources are declared by ActionSpec and dispatched like tools."""

from __future__ import annotations

import pytest
from mcp.server.mcpserver import MCPServer
from mcp.shared.exceptions import MCPError

from rhosocial.agentplane import (
    ActionSpec,
    AsyncApplication,
    AsyncMountedAction,
    FieldSpec,
    McpResourceBinding,
    ValidationError,
    mapping_input,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.surfaces.async_ import abare_surface

RunInput = mapping_input("RunInput", (FieldSpec("run_id", "string", required=True),))


class _ReadStatus(AsyncAction):
    async def run(self, ctx):
        return {
            "run_id": ctx.input.run_id,
            "subject": ctx.identity.subject if ctx.identity else None,
        }


def _spec(*, scopes=frozenset()) -> ActionSpec:
    return ActionSpec(
        id="run.status",
        action=_ReadStatus(),
        track="async",
        input=RunInput,
        scopes=scopes,
        credential="none" if not scopes else "required",
        surfaces=frozenset({"mcp"}),
        mcp_resource=McpResourceBinding(
            uri="tracker://runs/{run_id}/status",
            name="run-status",
            description="A run's status",
        ),
    )


def _server(spec: ActionSpec | None = None, surface: object | None = None) -> MCPServer:
    server = MCPServer("test")
    application = AsyncApplication(
        title="test",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec or _spec(), surface="mcp"),),
        surfaces={"mcp": surface or abare_surface("mcp")},
    )
    application.mount_mcp(server)
    return server


async def test_template_is_registered_from_the_spec() -> None:
    templates = _server()._resource_manager.list_templates()
    assert [template.uri_template for template in templates] == ["tracker://runs/{run_id}/status"]
    assert templates[0].name == "run-status"
    assert templates[0].description == "A run's status"


async def test_reading_the_template_dispatches_the_action() -> None:
    template = _server()._resource_manager.list_templates()[0]
    assert await template.fn(run_id="7") == {"run_id": "7", "subject": None}


async def test_the_verified_identity_reaches_the_action() -> None:
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    template = _server()._resource_manager.list_templates()[0]
    access = AccessToken(token="t", client_id="c", scopes=[], subject="alice")
    marker = auth_context_var.set(AuthenticatedUser(access))
    try:
        assert await template.fn(run_id="9") == {"run_id": "9", "subject": "alice"}
    finally:
        auth_context_var.reset(marker)


async def test_a_refused_action_becomes_a_resource_error() -> None:
    from mcp.server.auth.middleware.auth_context import auth_context_var
    from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
    from mcp.server.auth.provider import AccessToken

    from rhosocial.agentplane import AccessConfig
    from rhosocial.agentplane.surfaces.async_ import arest_surface

    surface = arest_surface(access=AccessConfig(credential="bearer"), name="mcp")
    template = _server(
        _spec(scopes=frozenset({"svc.hooks:read"})), surface
    )._resource_manager.list_templates()[0]
    access = AccessToken(token="t", client_id="c", scopes=[], subject="eve")
    marker = auth_context_var.set(AuthenticatedUser(access))
    try:
        with pytest.raises(MCPError) as caught:
            await template.fn(run_id="1")
    finally:
        auth_context_var.reset(marker)

    # A resource read has no `isError` channel, so its refusal travels in the
    # protocol error's data — the same object a tool puts in structuredContent.
    payload = caught.value.data
    assert payload["code"] == "forbidden"
    assert payload["family"] == "unauthorized"
    assert payload["uri"] == "tracker://runs/{run_id}/status"


def test_duplicate_resource_uris_are_refused() -> None:
    import dataclasses

    server = MCPServer("test")
    first = _spec()
    second = dataclasses.replace(first, id="run.status.again")
    application = AsyncApplication(
        title="test",
        settings=None,
        container=AsyncContainer(),
        actions=(
            AsyncMountedAction(spec=first, surface="mcp"),
            AsyncMountedAction(spec=second, surface="mcp"),
        ),
        surfaces={"mcp": abare_surface("mcp")},
    )
    with pytest.raises(ValidationError):
        application.mount_mcp(server)
