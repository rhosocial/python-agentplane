# tests/integration/test_keycloak_e2e.py
"""End-to-end against a real local Keycloak (deploy/keycloak).

Opt-in: set ``AP_KEYCLOAK_E2E=1`` plus the bootstrap admin credentials, and
have the container reachable at ``AP_KEYCLOAK_URL`` (default
``http://127.0.0.1:8080``). The test provisions one temporary confidential
client with a service account, an audience mapper and the realm's
``user.users:read`` scope, gets a real token, and resolves it through
:class:`AsyncKeycloakResolver`. The client is deleted afterwards so the realm
matches its config-as-code file again.
"""

from __future__ import annotations

import json
import os
import secrets
from collections.abc import AsyncIterator
from typing import Any

import httpx
import jwt
import pytest

from rhosocial.agentplane.security.jwks import AsyncJwksCache
from rhosocial.agentplane.security.keycloak import AsyncKeycloakResolver, KeycloakConfig

BASE = os.environ.get("AP_KEYCLOAK_URL", "http://127.0.0.1:8080").rstrip("/")
REALM = os.environ.get("AP_KEYCLOAK_REALM", "rhosocial")
ADMIN_USER = os.environ.get("AP_KEYCLOAK_ADMIN_USER", "")
ADMIN_PASSWORD = os.environ.get("AP_KEYCLOAK_ADMIN_PASSWORD", "")
AUDIENCE = "agentplane-e2e"

pytestmark = pytest.mark.skipif(
    os.environ.get("AP_KEYCLOAK_E2E") != "1" or not (ADMIN_USER and ADMIN_PASSWORD),
    reason=(
        "set AP_KEYCLOAK_E2E=1 and AP_KEYCLOAK_ADMIN_USER/PASSWORD to run "
        "against a local Keycloak"
    ),
)

ISSUER = f"{BASE}/realms/{REALM}"
JWKS_URI = f"{ISSUER}/protocol/openid-connect/certs"


@pytest.fixture()
async def http() -> AsyncIterator[httpx.AsyncClient]:
    async with httpx.AsyncClient(base_url=BASE, timeout=15.0) as client:
        yield client


async def _admin_token(http: httpx.AsyncClient) -> str:
    response = await http.post(
        "/realms/master/protocol/openid-connect/token",
        data={
            "grant_type": "password",
            "client_id": "admin-cli",
            "username": ADMIN_USER,
            "password": ADMIN_PASSWORD,
        },
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


async def _scope_id(http: httpx.AsyncClient, headers: dict[str, str], name: str) -> str:
    response = await http.get(f"/admin/realms/{REALM}/client-scopes", headers=headers)
    response.raise_for_status()
    for scope in response.json():
        if scope["name"] == name:
            return str(scope["id"])
    raise AssertionError(f"realm has no client scope {name!r}")


async def _provision_client(
    http: httpx.AsyncClient, headers: dict[str, str]
) -> tuple[str, str, str]:
    """Create one temporary service-account client; return (id, client_id, secret)."""
    client_id = f"agentplane-e2e-{secrets.token_hex(4)}"
    secret = secrets.token_urlsafe(24)
    created = await http.post(
        f"/admin/realms/{REALM}/clients",
        headers=headers,
        json={
            "clientId": client_id,
            "publicClient": False,
            "secret": secret,
            "serviceAccountsEnabled": True,
            "standardFlowEnabled": False,
            "directAccessGrantsEnabled": False,
        },
    )
    created.raise_for_status()

    listed = await http.get(
        f"/admin/realms/{REALM}/clients", headers=headers, params={"clientId": client_id}
    )
    listed.raise_for_status()
    uuid = listed.json()[0]["id"]

    scope = await _scope_id(http, headers, "user.users:read")
    assigned = await http.put(
        f"/admin/realms/{REALM}/clients/{uuid}/default-client-scopes/{scope}",
        headers=headers,
    )
    assigned.raise_for_status()

    ghat = await _scope_id(http, headers, "ghat.runs:read")
    assigned = await http.put(
        f"/admin/realms/{REALM}/clients/{uuid}/default-client-scopes/{ghat}",
        headers=headers,
    )
    assigned.raise_for_status()

    mapper = await http.post(
        f"/admin/realms/{REALM}/clients/{uuid}/protocol-mappers/models",
        headers=headers,
        json={
            "name": AUDIENCE,
            "protocol": "openid-connect",
            "protocolMapper": "oidc-audience-mapper",
            "config": {
                "included.custom.audience": AUDIENCE,
                "access.token.claim": "true",
                "id.token.claim": "false",
            },
        },
    )
    mapper.raise_for_status()
    return uuid, client_id, secret


async def _delete_client(http: httpx.AsyncClient, headers: dict[str, str], uuid: str) -> None:
    await http.delete(f"/admin/realms/{REALM}/clients/{uuid}", headers=headers)


async def _service_token(http: httpx.AsyncClient, client_id: str, secret: str) -> str:
    response = await http.post(
        f"/realms/{REALM}/protocol/openid-connect/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": "user.users:read ghat.runs:read",
        },
    )
    response.raise_for_status()
    return str(response.json()["access_token"])


async def test_real_keycloak_token_resolves(http: httpx.AsyncClient) -> None:
    headers = {"Authorization": f"Bearer {await _admin_token(http)}"}
    uuid, client_id, secret = await _provision_client(http, headers)
    try:
        token = await _service_token(http, client_id, secret)
        claims = jwt.decode(token, options={"verify_signature": False})
        assert AUDIENCE in claims["aud"]
        assert "user.users:read" in claims.get("scope", "").split()
        assert "ghat.runs:read" in claims.get("scope", "").split()

        resolver = AsyncKeycloakResolver(
            KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
            cache=AsyncJwksCache(JWKS_URI),
        )
        try:
            principal = await resolver.resolve(token)
        finally:
            await resolver.aclose()

        assert principal is not None
        assert principal.subject == claims["sub"]
        assert "user.users:read" in principal.scopes
        assert "ghat.runs:read" in principal.scopes
        assert principal.claims["iss"] == ISSUER
    finally:
        await _delete_client(http, headers, uuid)


async def test_wrong_audience_is_refused(http: httpx.AsyncClient) -> None:
    headers = {"Authorization": f"Bearer {await _admin_token(http)}"}
    uuid, client_id, secret = await _provision_client(http, headers)
    try:
        token = await _service_token(http, client_id, secret)
        resolver = AsyncKeycloakResolver(
            KeycloakConfig(issuer=ISSUER, audience="not-this-service", jwks_uri=JWKS_URI),
            cache=AsyncJwksCache(JWKS_URI),
        )
        try:
            assert await resolver.resolve(token) is None
        finally:
            await resolver.aclose()
    finally:
        await _delete_client(http, headers, uuid)


# --- the full chain: Keycloak token -> verifier -> MCP HTTP -> tool -----------


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def test_real_keycloak_token_mcp_http_round_trip(http: httpx.AsyncClient) -> None:
    import asyncio
    import threading

    import httpx2
    import uvicorn
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client
    from mcp.server.auth.settings import AuthSettings
    from mcp.server.mcpserver import MCPServer
    from pydantic import AnyHttpUrl

    from rhosocial.agentplane import (
        ActionContext,
        ActionSpec,
        AsyncApplication,
        AsyncMountedAction,
        McpBinding,
    )
    from rhosocial.agentplane.action.async_ import AsyncAction
    from rhosocial.agentplane.core.container.async_ import AsyncContainer
    from rhosocial.agentplane.shell.mcp.auth import KeycloakTokenVerifier
    from rhosocial.agentplane.surfaces.async_ import abare_surface

    headers = {"Authorization": f"Bearer {await _admin_token(http)}"}
    uuid, client_id, secret = await _provision_client(http, headers)
    resolver = None
    uvicorn_server = None
    thread = None
    loops: dict[str, Any] = {}
    try:
        token = await _service_token(http, client_id, secret)
        claims = jwt.decode(token, options={"verify_signature": False})
        port = _free_port()
        resource = f"http://127.0.0.1:{port}"

        class Echo(AsyncAction):
            async def run(self, ctx: ActionContext) -> dict[str, str | None]:
                return {"subject": ctx.identity.subject if ctx.identity else None}

        resolver = AsyncKeycloakResolver(
            KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
            cache=AsyncJwksCache(JWKS_URI),
        )
        server = MCPServer(
            "e2e",
            token_verifier=KeycloakTokenVerifier(resolver),
            auth=AuthSettings(
                issuer_url=AnyHttpUrl(ISSUER),
                resource_server_url=AnyHttpUrl(resource),
                required_scopes=[],
                validate_token_resource=False,
            ),
        )
        spec = ActionSpec(
            id="echo",
            action=Echo(),
            track="async",
            credential="none",
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="echo"),
        )
        AsyncApplication(
            title="e2e",
            settings=None,
            container=AsyncContainer(),
            actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
            surfaces={"mcp": abare_surface("mcp")},
        ).mount_mcp(server)

        config = uvicorn.Config(
            server.streamable_http_app(host="127.0.0.1"),
            host="127.0.0.1",
            port=port,
            log_level="warning",
        )
        uvicorn_server = uvicorn.Server(config)

        def _serve() -> None:
            # Own the loop so cleanup can run on it: the JWKS client's
            # connections are created in this loop, not in pytest's.
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            loops["loop"] = loop
            try:
                loop.run_until_complete(uvicorn_server.serve())
            finally:
                loop.close()

        thread = threading.Thread(target=_serve, daemon=True)
        thread.start()
        for _ in range(100):
            if uvicorn_server.started:
                break
            await asyncio.sleep(0.05)
        assert uvicorn_server.started, "the MCP HTTP server did not start"

        async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {token}"}) as http_client:
            async with streamable_http_client(f"{resource}/mcp", http_client=http_client) as (
                read,
                write,
            ):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool("echo", {})

        assert result.is_error is False
        payload = json.loads(result.content[0].text)  # type: ignore[union-attr]
        assert payload == {"subject": claims["sub"]}
    finally:
        if resolver is not None:
            loop = loops.get("loop")
            if loop is not None and not loop.is_closed():
                asyncio.run_coroutine_threadsafe(resolver.aclose(), loop).result(timeout=10)
            else:
                await resolver.aclose()
        if uvicorn_server is not None:
            uvicorn_server.should_exit = True
        if thread is not None:
            thread.join(timeout=10)
        await _delete_client(http, headers, uuid)
