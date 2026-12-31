# tests/unit/test_mcp_transport.py
"""The assembled MCP transport: the ASGI layers and both wire shapes.

Two things are pinned here that no single layer can prove:

* **the default** is Streamable HTTP at 2026-07-28, stateless: ``server/discover``
  advertises the modern revision, a tool runs without a handshake or a session,
  and a read-only credential is refused the write tool with a 403 that names
  the missing scope;
* **``backchannel=True``** is the opt-in 2025-era session transport: discover
  advertises only the legacy revision, ``initialize`` issues a session, GET and
  DELETE need a credential, a session is not reusable by another subject, and a
  ``elicitation/create`` travels back to the client mid-call.

The layer tests at the top drive each middleware alone with a recorder in place
of the SDK, because an ordering mistake between them is invisible from HTTP.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import socket
from typing import Any

import httpx2
import pytest
import uvicorn
from asgi_lifespan import LifespanManager
from mcp import types
from mcp.client.session import ClientRequestContext, ClientSession
from mcp.client.streamable_http import streamable_http_client
from mcp.server.mcpserver import Context, MCPServer
from mcp.server.transport_security import TransportSecuritySettings

from rhosocial.agentplane import (
    BACKCHANNEL_PROTOCOL_VERSION,
    NO_SCOPE,
    PROTOCOL_REVISION,
    ConfigurationError,
    JwksCache,
    JwtTokenVerifier,
    ResourceEndpoints,
    ScopeEnforcement,
    ServiceConfig,
    auth_settings,
    build_mcp_app,
    parse_bearer,
    protected_resource_metadata_url,
    scope_challenge,
)
from rhosocial.agentplane.shell.mcp.middleware import ProtocolRevisionGate
from tests.unit.conftest import ISSUER, JWKS_URI, RESOURCE, FakeJwks, SigningKey

ACCEPT = "application/json, text/event-stream"
ALLOWED_HOST = "calendar.example.com"
SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=[ALLOWED_HOST],
    allowed_origins=[f"https://{ALLOWED_HOST}"],
)

#: The live tests speak to a real uvicorn listener, so the Host is a loopback
#: address with an ephemeral port rather than the resource's public name.
LIVE_SECURITY = TransportSecuritySettings(
    enable_dns_rebinding_protection=True,
    allowed_hosts=["127.0.0.1:*"],
    allowed_origins=["http://127.0.0.1:*"],
)


# -- a recorder in place of the SDK ---------------------------------------


class Recorder:
    """A downstream ASGI app that records what it was given."""

    def __init__(self, status: int = 200) -> None:
        self.status = status
        self.calls = 0
        self.body = b""

    async def __call__(self, scope, receive, send) -> None:
        self.calls += 1
        chunks = []
        more = True
        while more:
            message = await receive()
            if message["type"] == "http.request":
                chunks.append(message.get("body", b""))
                more = bool(message.get("more_body", False))
        self.body = b"".join(chunks)
        await send(
            {
                "type": "http.response.start",
                "status": self.status,
                "headers": [(b"content-type", b"application/json")],
            }
        )
        await send({"type": "http.response.body", "body": b'{"ok":true}'})


class AsgiClient:
    """Drives one ASGI app with a hand-built scope and collects the response."""

    def __init__(self, app: Any) -> None:
        self.app = app
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.body = b""

    async def request(
        self,
        method: str = "POST",
        path: str = "/mcp",
        body: bytes = b"",
        token: str | None = None,
        chunked: bool = False,
    ) -> AsgiClient:
        headers: list[tuple[bytes, bytes]] = [(b"content-type", b"application/json")]
        if token is not None:
            headers.append((b"authorization", f"Bearer {token}".encode()))

        scope: dict[str, Any] = {
            "type": "http",
            "method": method,
            "path": path,
            "headers": headers,
        }
        if chunked:
            messages = [
                {"type": "http.request", "body": body[:10], "more_body": True},
                {"type": "http.request", "body": body[10:], "more_body": False},
            ]
        else:
            messages = [{"type": "http.request", "body": body, "more_body": False}]
        pending = list(messages)

        async def receive() -> dict[str, Any]:
            return pending.pop(0) if pending else {"type": "http.disconnect"}

        sent: list[dict[str, Any]] = []

        async def send(message: dict[str, Any]) -> None:
            sent.append(message)

        await self.app(scope, receive, send)

        for message in sent:
            if message["type"] == "http.response.start":
                self.status = message["status"]
                self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            elif message["type"] == "http.response.body":
                self.body += message.get("body", b"")
        return self

    def json(self) -> Any:
        return json.loads(self.body)


def call(name: str, **params: Any) -> bytes:
    return json.dumps(
        {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, **params}}
    ).encode()


def make_config() -> ServiceConfig:
    return ServiceConfig(
        resource=RESOURCE,
        scopes=["notes:read", "notes:write"],
        tool_scopes={
            "whoami": NO_SCOPE,
            "list_notes": "notes:read",
            "add_note": "notes:write",
            "ask_for_link": NO_SCOPE,
        },
    )


def make_parts(fake_jwks: FakeJwks, clock: Any) -> tuple[ServiceConfig, Any, MCPServer]:
    """A real ``MCPServer`` and verifier; the transport is chosen by the caller."""
    config = make_config()
    cache = JwksCache(JWKS_URI, fetch=fake_jwks.fetch, clock=clock)
    verifier = JwtTokenVerifier(
        cache,
        issuer=ISSUER,
        resource=config.resource,
        scope_set=config.policy.vocabulary,
    )
    server = MCPServer(
        name="notes",
        version="0.1.0",
        auth=auth_settings(ISSUER, config.resource),
        token_verifier=verifier,
    )

    notes: list[str] = []

    @server.tool(description="Say who is calling.")
    async def whoami() -> str:
        return "someone"

    @server.tool(description="List note titles.")
    async def list_notes() -> list[str]:
        return notes

    @server.tool(description="Add a note.")
    async def add_note(title: str) -> str:
        notes.append(title)
        return f"added {title}"

    @server.tool(description="Ask the client to open a URL.")
    async def ask_for_link(ctx: Context) -> str:
        result = await ctx.elicit_url(
            message="Open the review link",
            url="https://links.example.com/review",
            elicitation_id="link-1",
        )
        return result.action

    return config, verifier, server


def make_app(config: ServiceConfig, verifier: Any, server: MCPServer, **kwargs: Any) -> Any:
    kwargs.setdefault("resolve_projection", False)
    kwargs.setdefault("transport_security", SECURITY)
    return build_mcp_app(server, config=config, verifier=verifier, **kwargs)


@pytest.fixture
def default_app(fake_jwks: FakeJwks, clock: Any) -> Any:
    config, verifier, server = make_parts(fake_jwks, clock)
    return make_app(config, verifier, server)


@pytest.fixture
def backchannel_app(fake_jwks: FakeJwks, clock: Any) -> Any:
    config, verifier, server = make_parts(fake_jwks, clock)
    return make_app(
        config,
        verifier,
        server,
        backchannel=True,
        max_sessions=16,
        session_idle_timeout=900.0,
    )


def client_for(
    app: Any, token: str | None = None, *, host: str = ALLOWED_HOST
) -> httpx2.AsyncClient:
    headers = {"accept": ACCEPT, "content-type": "application/json"}
    if token is not None:
        headers["authorization"] = f"Bearer {token}"
    return httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app),
        base_url=f"https://{host}",
        headers=headers,
        follow_redirects=True,
    )


def rpc(method: str, params: Any = None, request_id: int = 1) -> dict[str, Any]:
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": request_id, "method": method}
    if params is not None:
        body["params"] = params
    return body


def initialize_body() -> dict[str, Any]:
    return rpc(
        "initialize",
        {
            "protocolVersion": BACKCHANNEL_PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "backchannel-test", "version": "1.0"},
        },
    )


def sse_json(text: str) -> dict[str, Any]:
    """The JSON-RPC payload out of a single-event SSE response."""
    for line in text.splitlines():
        if line.startswith("data:"):
            return json.loads(line[5:].strip())
    return json.loads(text)


async def open_session(client: httpx2.AsyncClient) -> dict[str, Any]:
    """The legacy handshake, returning the response and its session id."""
    response = await client.post("/mcp", json=initialize_body())
    assert response.status_code == 200, response.text
    return {"response": response, "session": response.headers["mcp-session-id"]}


# -- layer: per-tool scope enforcement ------------------------------------


def scope_app(config: ServiceConfig, verifier: Any) -> tuple[Any, Recorder]:
    recorder = Recorder()
    return ScopeEnforcement(recorder, config=config, verifier=verifier), recorder


async def test_missing_scope_is_a_403_with_a_usable_challenge(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(body=call("add_note"), token=signing_key.sign(scope="notes:read"))

    assert client.status == 403
    challenge = client.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge
    # Both parts matter: a client told it is insufficient but not which scope
    # retries the same scope and fails again.
    assert 'scope="notes:write"' in challenge
    assert f'resource_metadata="{protected_resource_metadata_url(config)}"' in challenge
    assert client.json()["error"] == "insufficient_scope"
    assert recorder.calls == 0, "the request must not reach the tool"


async def test_present_scope_reaches_the_tool(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(
        body=call("add_note", title="x"), token=signing_key.sign(scope="notes:write")
    )

    assert client.status == 200
    assert recorder.calls == 1
    assert recorder.body, "the body must be replayed — the tool has to see it"


async def test_a_read_only_token_is_not_locked_out_of_reads(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """The reason the SDK's all-or-nothing `required_scopes` is left empty: a
    read-only credential is the normal case for an agent."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, _ = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(body=call("list_notes"), token=signing_key.sign(scope="notes:read"))

    assert client.status == 200


async def test_unlisted_tool_is_refused(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """An unknown tool name means the two sides disagree. Fail closed."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(body=call("drop_everything"), token=signing_key.sign(scope="notes:write"))

    assert client.status == 403
    assert recorder.calls == 0


async def test_no_credential_is_left_to_the_sdk(fake_jwks: FakeJwks, clock: Any) -> None:
    """Answering here would produce a 401 without the challenge that starts
    discovery, so a client could never authenticate at all."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(body=call("add_note"))

    assert client.status == 200  # the recorder answers 200
    assert recorder.calls == 1, "no credential means defer, not refuse"


async def test_an_unresolvable_token_is_left_to_the_sdk(fake_jwks: FakeJwks, clock: Any) -> None:
    """Expired, wrong audience, unknown key — all of them are 401 territory. A
    403 here would misreport the cause and skip the challenge."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(
        body=call("add_note"),
        token="eyJhbGciOiJFUzI1NiJ9.eyJzdWIiOiJ4In0.nope",
    )

    assert recorder.calls == 1, "the SDK must answer, not this layer"
    assert client.status == 200


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"[]",
        b'{"method": "tools/call"}',
        b'{"method": "tools/call", "params": "nope"}',
        b'{"method": "tools/call", "params": {"name": 7}}',
        b'{"method": "tools/call", "params": {}}',
    ],
)
async def test_a_malformed_body_falls_through_to_the_sdk(
    fake_jwks: FakeJwks, clock: Any, body: bytes
) -> None:
    """Raising here would turn a bad request into an exception raised inside the
    authentication path, instead of the SDK's clean 400."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(body=body, token="whatever")

    assert recorder.calls == 1


async def test_a_non_tool_call_is_not_inspected(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)

    await client.request(
        body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode(),
        token=signing_key.sign(scope=""),
    )

    assert client.status == 200
    assert recorder.calls == 1


async def test_oversized_body_is_refused_before_buffering(fake_jwks: FakeJwks, clock: Any) -> None:
    """The SDK's own cap runs *after* this middleware, so without a cap here an
    unauthenticated caller could make the process buffer anything."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    app._max_body = 64  # type: ignore[attr-defined]
    client = AsgiClient(app)

    await client.request(body=b"x" * 500, token="whatever")

    assert client.status == 413
    assert recorder.calls == 0


async def test_a_chunked_body_is_reassembled(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """The body is read to find the tool name, but the tool still has to see it
    — otherwise every request arrives with an empty body."""
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = scope_app(config, verifier)
    client = AsgiClient(app)
    body = call("list_notes")

    await client.request(body=body, token=signing_key.sign(scope="notes:read"), chunked=True)

    assert client.status == 200
    assert json.loads(recorder.body)["method"] == "tools/call"


# -- layer: the revision gate --------------------------------------------


def gate(config: ServiceConfig, verifier: Any, *, enforce: bool) -> tuple[Any, Recorder]:
    recorder = Recorder()
    return (
        ScopeEnforcement(
            ProtocolRevisionGate(recorder, enforce=enforce), config=config, verifier=verifier
        ),
        recorder,
    )


async def test_the_gate_off_lets_a_legacy_request_through(fake_jwks: FakeJwks, clock: Any) -> None:
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = gate(config, verifier, enforce=False)

    await AsgiClient(app).request(
        body=json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode(),
        token="whatever",
    )

    assert recorder.calls == 1


@pytest.mark.parametrize("version", ["2025-11-25", "2025-06-18", None])
async def test_the_gate_refuses_every_other_revision(
    fake_jwks: FakeJwks, clock: Any, version: str | None
) -> None:
    config, verifier, _ = make_parts(fake_jwks, clock)
    app, recorder = gate(config, verifier, enforce=True)
    headers = [(b"content-type", b"application/json")]
    if version is not None:
        headers.append((b"mcp-protocol-version", version.encode()))

    # The AsgiClient cannot express the version header, so the gate is driven
    # with a hand-built scope. This is the only place a raw scope is needed.
    sent: list[dict[str, Any]] = []

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    await app(
        {"type": "http", "method": "POST", "path": "/mcp", "headers": headers},
        receive,
        send,
    )

    assert sent[0]["status"] == 400
    body = json.loads(sent[1]["body"])
    assert body["error"]["code"] == -32022
    assert body["error"]["data"]["supported"] == [PROTOCOL_REVISION]
    assert recorder.calls == 0


# -- layer: the two unauthenticated endpoints ----------------------------


class _Issuer:
    def __init__(self, issuer: str) -> None:
        self._issuer = issuer

    def metadata(self) -> dict[str, object]:
        return {"authorization_servers": [self._issuer]}


async def test_protected_resource_metadata_is_served(fake_jwks: FakeJwks, clock: Any) -> None:
    from rhosocial.agentplane import PRM_PATH

    config, _, _ = make_parts(fake_jwks, clock)
    client = AsgiClient(ResourceEndpoints(config, source=_Issuer(ISSUER)))

    await client.request(method="GET", path=PRM_PATH)

    assert client.status == 200
    assert client.json()["resource"] == RESOURCE
    assert client.json()["authorization_servers"] == [ISSUER]
    assert "max-age" in client.headers["cache-control"]


async def test_health_is_ok_without_a_probe(fake_jwks: FakeJwks, clock: Any) -> None:
    from rhosocial.agentplane import HEALTH_PATH

    config, _, _ = make_parts(fake_jwks, clock)
    client = AsgiClient(ResourceEndpoints(config))

    await client.request(method="GET", path=HEALTH_PATH)

    assert client.status == 200
    assert client.json() == {"status": "ok"}


@pytest.mark.parametrize("probe", ["raises", "says-no"])
async def test_health_reports_503_when_the_probe_fails(
    fake_jwks: FakeJwks, clock: Any, probe: str
) -> None:
    """A health check that never touches the database reports a container that
    is running but unable to answer a single tool call."""
    from rhosocial.agentplane import HEALTH_PATH

    async def broken() -> bool:
        if probe == "raises":
            raise RuntimeError("pool exhausted")
        return False

    config, _, _ = make_parts(fake_jwks, clock)
    client = AsgiClient(ResourceEndpoints(config, health=broken))

    await client.request(method="GET", path=HEALTH_PATH)

    assert client.status == 503


async def test_an_unknown_path_is_404(fake_jwks: FakeJwks, clock: Any) -> None:
    config, _, _ = make_parts(fake_jwks, clock)
    client = AsgiClient(ResourceEndpoints(config))

    await client.request(method="GET", path="/nope")

    assert client.status == 404


# -- assembly: the refusals ----------------------------------------------


def test_build_mcp_app_refuses_an_unauthenticated_server(fake_jwks: FakeJwks, clock: Any) -> None:
    """An ``MCPServer`` built without auth serves every tool to every caller and
    says nothing. That is not worth discovering in production."""
    config, verifier, _ = make_parts(fake_jwks, clock)

    with pytest.raises(ConfigurationError, match="no auth settings"):
        build_mcp_app(MCPServer(name="notes"), config=config, verifier=verifier)


def test_json_response_cannot_be_combined_with_the_backchannel(
    fake_jwks: FakeJwks, clock: Any
) -> None:
    """A JSON response drops the request-scoped stream the elicitation rides on."""
    config, verifier, server = make_parts(fake_jwks, clock)
    with pytest.raises(ConfigurationError, match="json_response"):
        make_app(config, verifier, server, backchannel=True, json_response=True)


def test_the_revision_gate_cannot_be_combined_with_the_backchannel(
    fake_jwks: FakeJwks, clock: Any
) -> None:
    """The gate refuses the handshake this mode negotiates."""
    config, verifier, server = make_parts(fake_jwks, clock)
    with pytest.raises(ConfigurationError, match="enforce_protocol_revision"):
        make_app(config, verifier, server, backchannel=True, enforce_protocol_revision=True)


def test_the_transport_shape_cannot_be_passed_twice(fake_jwks: FakeJwks, clock: Any) -> None:
    config, verifier, server = make_parts(fake_jwks, clock)
    with pytest.raises(ConfigurationError, match="stateless_http"):
        make_app(config, verifier, server, backchannel=True, stateless_http=True)


@pytest.mark.parametrize(
    ("kwargs", "match"),
    [
        ({"max_sessions": 0}, "max_sessions"),
        ({"session_idle_timeout": 0}, "session_idle_timeout"),
        ({"session_idle_timeout": float("inf")}, "session_idle_timeout"),
    ],
)
def test_an_impossible_session_budget_is_refused(
    fake_jwks: FakeJwks, clock: Any, kwargs: dict[str, Any], match: str
) -> None:
    config, verifier, server = make_parts(fake_jwks, clock)
    with pytest.raises(ConfigurationError, match=match):
        make_app(config, verifier, server, backchannel=True, **kwargs)


# -- the default wire shape must not move --------------------------------


async def test_the_default_401_carries_the_discovery_challenge(default_app) -> None:
    """Without ``resource_metadata`` a client has nothing to follow."""
    async with LifespanManager(default_app), client_for(default_app) as client:
        response = await client.post("/mcp", json=rpc("tools/list"))

    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    # A request without credentials gets a plain Bearer challenge next to the
    # discovery pointer: ``invalid_token`` is for a token that was presented
    # and rejected, and this request presented none.
    assert challenge.startswith("Bearer")
    assert "invalid_token" not in challenge
    assert "/.well-known/oauth-protected-resource" in challenge


async def test_the_prm_document_names_the_real_vocabulary(default_app) -> None:
    """The SDK derives its own document from ``required_scopes``, which is empty
    by design. Ours comes from the enforced vocabulary — the one a client
    actually reaches."""
    async with LifespanManager(default_app), client_for(default_app) as client:
        response = await client.get("/.well-known/oauth-protected-resource")

    assert response.status_code == 200
    document = response.json()
    assert document["resource"] == RESOURCE
    assert document["authorization_servers"] == [ISSUER]
    assert document["scopes_supported"] == ["notes:read", "notes:write"]


async def test_the_health_probe_is_unauthenticated(default_app) -> None:
    async with LifespanManager(default_app), client_for(default_app) as client:
        response = await client.get("/healthz")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_the_default_advertises_the_modern_revision(
    default_app, signing_key: SigningKey
) -> None:
    token = signing_key.sign(scope="notes:read notes:write")
    meta = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_REVISION,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post(
            "/mcp",
            json=rpc("server/discover", {"_meta": meta}),
            headers={
                "mcp-protocol-version": PROTOCOL_REVISION,
                "mcp-method": "server/discover",
            },
        )

    assert response.status_code == 200, response.text
    assert response.json()["result"]["supportedVersions"] == [PROTOCOL_REVISION]
    assert BACKCHANNEL_PROTOCOL_VERSION not in response.json()["result"]["supportedVersions"]


async def test_the_default_initialize_issues_no_session(
    default_app, signing_key: SigningKey
) -> None:
    """The SDK answers a legacy handshake even here; it must not start a session."""
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post("/mcp", json=initialize_body())

    assert response.status_code == 200, response.text
    assert "mcp-session-id" not in response.headers
    assert sse_json(response.text)["result"]["protocolVersion"] == BACKCHANNEL_PROTOCOL_VERSION


def modern_call(name: str, arguments: Any = None) -> dict[str, Any]:
    """A ``tools/call`` in modern shape: no session id, version in ``_meta``."""
    meta = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_REVISION,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    return {
        "body": rpc("tools/call", {"name": name, "arguments": arguments or {}, "_meta": meta}),
        "headers": {
            "mcp-protocol-version": PROTOCOL_REVISION,
            "mcp-method": "tools/call",
            # SEP-2243 requires the routing headers to agree with the body; the
            # SDK refuses a mismatch before any scope decision is reached.
            "mcp-name": name,
        },
    }


async def test_a_tool_runs_without_a_handshake_or_a_session(
    default_app, signing_key: SigningKey
) -> None:
    """The core 2026-07-28 property: no ``initialize``, no ``Mcp-Session-Id``."""
    token = signing_key.sign(scope="notes:read notes:write")
    write = modern_call("add_note", {"title": "modern"})
    read = modern_call("list_notes")

    async with LifespanManager(default_app), client_for(default_app, token) as client:
        first = await client.post("/mcp", json=write["body"], headers=write["headers"])
        second = await client.post("/mcp", json=read["body"], headers=read["headers"])

    assert first.status_code == 200, first.text
    assert "added modern" in first.text
    assert second.status_code == 200, second.text
    assert "modern" in second.text
    assert "mcp-session-id" not in first.headers


async def test_a_read_only_token_is_refused_the_write_tool(default_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read")
    write = modern_call("add_note", {"title": "nope"})

    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post("/mcp", json=write["body"], headers=write["headers"])

    assert response.status_code == 403, response.text
    challenge = response.headers["www-authenticate"]
    assert 'error="insufficient_scope"' in challenge
    assert 'scope="notes:write"' in challenge
    assert advertised_url(challenge).endswith("/.well-known/oauth-protected-resource/mcp")


async def test_the_challenge_advertised_url_actually_resolves(default_app, signing_key) -> None:
    """The whole discovery chain: 401 -> URL -> document.

    Worth a test of its own because the two halves are produced by different
    code — the SDK builds the 401 challenge, this shell builds the 403 one — and
    they once disagreed.
    """
    token = signing_key.sign(scope="notes:read")
    write = modern_call("add_note", {"title": "nope"})
    async with LifespanManager(default_app), client_for(default_app, token) as client:
        denied = await client.post("/mcp", json=write["body"], headers=write["headers"])
        advertised = advertised_url(denied.headers["www-authenticate"])
        fetched = await client.get(advertised)

    assert denied.status_code == 403
    assert fetched.status_code == 200, fetched.text
    assert fetched.json()["resource"] == RESOURCE


def advertised_url(challenge: str) -> str:
    return challenge.split('resource_metadata="')[1].split('"')[0]


# -- the refusal payload on the wire -------------------------------------


def _refusing_application(tool: str = "refuse") -> Any:
    """A shell-mounted tool whose only outcome is a refusal, with details."""
    from rhosocial.agentplane import ActionSpec, AsyncMountedAction, McpBinding, StateConflict
    from rhosocial.agentplane.action.async_ import AsyncAction
    from rhosocial.agentplane.application.async_ import AsyncApplication
    from rhosocial.agentplane.core.container.async_ import AsyncContainer
    from rhosocial.agentplane.surfaces.async_ import abare_surface

    class PlanHashMismatch(StateConflict):
        code = "plan_hash_mismatch"

    class _Refuse(AsyncAction):
        async def run(self, ctx):
            raise PlanHashMismatch(
                "the plan changed", details={"plan_hash": "abc", "changed": ["notes.title"]}
            )

    spec = ActionSpec(
        id="refuse",
        action=_Refuse(),
        track="async",
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool=tool),
    )
    return AsyncApplication(
        title="refusing",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
        surfaces={"mcp": abare_surface("mcp")},
    )


async def test_a_refusal_is_an_iserror_result_carrying_structured_content(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """The whole point of the shape: a client decodes it, it is not prose."""
    config, verifier, server = make_parts(fake_jwks, clock)
    config.register("refuse", "notes:read")
    _refusing_application().mount_mcp(server)
    app = make_app(config, verifier, server)
    token = signing_key.sign(scope="notes:read")
    request = modern_call("refuse")

    async with LifespanManager(app), client_for(app, token) as client:
        response = await client.post("/mcp", json=request["body"], headers=request["headers"])

    assert response.status_code == 200, response.text
    result = sse_json(response.text)["result"]
    # Still an `isError` result, not a protocol-level exception.
    assert result["isError"] is True
    assert result["structuredContent"] == {
        "code": "plan_hash_mismatch",
        "family": "conflict",
        "message": "the plan changed",
        "details": {"plan_hash": "abc", "changed": ["notes.title"]},
    }
    assert result["content"] == [{"type": "text", "text": "plan_hash_mismatch: the plan changed"}]


async def test_an_unknown_tool_refusal_names_its_family(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """The middleware owns this refusal, so it carries the same three fields."""
    config, verifier, server = make_parts(fake_jwks, clock)
    app = make_app(config, verifier, server)
    token = signing_key.sign(scope="notes:read")
    request = modern_call("drop_everything")

    async with LifespanManager(app), client_for(app, token) as client:
        response = await client.post("/mcp", json=request["body"], headers=request["headers"])

    assert response.status_code == 403
    body = response.json()
    assert body["error"] == "insufficient_scope"
    assert body["code"] == "unknown_tool"
    assert body["family"] == "not_found"
    assert body["details"] == {"tool": "drop_everything"}


async def test_a_scope_refusal_names_the_scope_it_wanted(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    config, verifier, server = make_parts(fake_jwks, clock)
    app = make_app(config, verifier, server)
    token = signing_key.sign(scope="notes:read")
    request = modern_call("add_note", {"title": "nope"})

    async with LifespanManager(app), client_for(app, token) as client:
        response = await client.post("/mcp", json=request["body"], headers=request["headers"])

    assert response.status_code == 403
    body = response.json()
    assert body["code"] == "forbidden"
    assert body["family"] == "unauthorized"
    assert body["details"] == {"required_scope": "notes:write"}


async def test_a_token_for_another_resource_is_refused(default_app, signing_key) -> None:
    """``aud`` is what separates two services."""
    token = signing_key.sign(scope="notes:read", audience="https://finance.example.com/mcp")
    read = modern_call("list_notes")

    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post("/mcp", json=read["body"], headers=read["headers"])

    assert response.status_code == 401
    assert "invalid_token" in response.headers["www-authenticate"]


async def test_an_expired_token_is_refused(default_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read", issued_ago=4000, expires_in=5)
    read = modern_call("list_notes")

    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post("/mcp", json=read["body"], headers=read["headers"])

    assert response.status_code == 401


async def test_an_oversized_body_is_refused(default_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read")
    async with LifespanManager(default_app), client_for(default_app, token) as client:
        response = await client.post("/mcp", content=b"x" * 200_000)

    assert response.status_code == 413


async def test_an_unknown_path_is_passed_through(default_app) -> None:
    """The outermost layer claims only the two endpoints it owns."""
    async with LifespanManager(default_app), client_for(default_app) as client:
        response = await client.get("/not-a-route")

    assert response.status_code == 404


# -- the default path's projection guard ---------------------------------


async def test_the_default_path_requires_a_registered_projection(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey, monkeypatch
) -> None:
    """The default resolves the projection, and nothing is registered here.

    So a service that forgot to register one gets a 503 — a loud, retryable
    failure — instead of queries with no ownership predicate, which would look
    like it worked.
    """
    from rhosocial.agentplane.security import identity as identity_module

    monkeypatch.setattr(identity_module, "_projection_resolver", [])
    config, verifier, server = make_parts(fake_jwks, clock)
    app = make_app(config, verifier, server, json_response=True, resolve_projection=True)
    token = signing_key.sign(scope="notes:read")
    call_body = rpc("tools/call", {"name": "list_notes", "arguments": {}})

    async with LifespanManager(app), client_for(app, token) as client:
        response = await client.post("/mcp", json=call_body)

    assert response.status_code == 503
    assert response.json()["error"] == "unavailable"


async def test_a_registered_projection_publishes_the_identity(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey, monkeypatch
) -> None:
    """When a service registers one, the request path resolves it once."""
    from rhosocial.agentplane import current_principal
    from rhosocial.agentplane.security import identity as identity_module

    resolved: list[str] = []

    async def resolver(principal) -> int:
        resolved.append(principal.subject)
        return 1

    monkeypatch.setattr(identity_module, "_projection_resolver", [resolver])
    config, verifier, server = make_parts(fake_jwks, clock)

    @server.tool(description="Who is calling, from the context variable.")
    async def who_calls_me() -> str:
        return current_principal().subject

    config.register("who_calls_me", NO_SCOPE)
    app = make_app(config, verifier, server, json_response=True, resolve_projection=True)
    token = signing_key.sign(scope="notes:read")
    call_body = rpc("tools/call", {"name": "who_calls_me", "arguments": {}})

    async with LifespanManager(app), client_for(app, token) as client:
        response = await client.post("/mcp", json=call_body)

    assert response.status_code == 200, response.text
    assert "u-123" in response.text
    assert resolved == ["u-123"]


# -- the back-channel transport ------------------------------------------


async def test_the_backchannel_advertises_only_the_legacy_revision(
    backchannel_app, signing_key: SigningKey
) -> None:
    """A modern answer would send the client down the one-way path."""
    token = signing_key.sign(scope="notes:read notes:write")
    meta = {
        "io.modelcontextprotocol/protocolVersion": PROTOCOL_REVISION,
        "io.modelcontextprotocol/clientCapabilities": {},
    }
    async with LifespanManager(backchannel_app), client_for(backchannel_app, token) as client:
        response = await client.post(
            "/mcp",
            json=rpc("server/discover", {"_meta": meta}),
            headers={
                "mcp-protocol-version": PROTOCOL_REVISION,
                "mcp-method": "server/discover",
            },
        )

    assert response.status_code == 200, response.text
    result = response.json()["result"]
    assert result["supportedVersions"] == [BACKCHANNEL_PROTOCOL_VERSION]
    assert PROTOCOL_REVISION not in result["supportedVersions"]
    assert result["resultType"] == "complete"
    assert "tools" in result["capabilities"]


async def test_the_backchannel_initializes_with_a_session(
    backchannel_app, signing_key: SigningKey
) -> None:
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(backchannel_app), client_for(backchannel_app, token) as client:
        opened = await open_session(client)
        payload = sse_json(opened["response"].text)

    assert payload["result"]["protocolVersion"] == BACKCHANNEL_PROTOCOL_VERSION
    assert opened["session"]


async def test_get_and_delete_require_a_credential(backchannel_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(backchannel_app):
        async with client_for(backchannel_app, token) as client:
            opened = await open_session(client)
        async with client_for(backchannel_app) as anonymous:
            get = await anonymous.get("/mcp", headers={"mcp-session-id": opened["session"]})
            delete = await anonymous.delete("/mcp", headers={"mcp-session-id": opened["session"]})

    assert get.status_code == 401
    assert delete.status_code == 401


async def test_a_get_stream_opens_for_the_credential_that_owns_it(
    backchannel_app, signing_key
) -> None:
    """The standalone stream is what carries a completion notification.

    Driven as raw ASGI rather than through the HTTP client: a live SSE response
    never completes, and a client that waits for a body would hang instead of
    reporting the status the server already sent.
    """
    import anyio

    token = signing_key.sign(scope="notes:read notes:write")
    started = anyio.Event()
    captured: dict[str, Any] = {}
    body_sent = False

    async def receive() -> dict[str, Any]:
        nonlocal body_sent
        if not body_sent:
            body_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await anyio.sleep_forever()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            captured["status"] = message["status"]
            captured["headers"] = {k.decode(): v.decode() for k, v in message["headers"]}
            started.set()

    async with LifespanManager(backchannel_app):
        async with client_for(backchannel_app, token) as client:
            opened = await open_session(client)
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "https",
            "path": "/mcp",
            "raw_path": b"/mcp",
            "query_string": b"",
            "headers": [
                (b"host", ALLOWED_HOST.encode()),
                (b"authorization", f"Bearer {token}".encode()),
                (b"mcp-session-id", opened["session"].encode()),
                (b"mcp-protocol-version", BACKCHANNEL_PROTOCOL_VERSION.encode()),
                (b"accept", ACCEPT.encode()),
            ],
            "server": (ALLOWED_HOST, 443),
            "client": ("127.0.0.1", 12345),
            "root_path": "",
        }
        async with anyio.create_task_group() as tg:
            tg.start_soon(backchannel_app, scope, receive, send)
            await started.wait()
            tg.cancel_scope.cancel()

    assert captured["status"] == 200
    assert captured["headers"]["content-type"].startswith("text/event-stream")


async def test_another_subject_cannot_reuse_the_session(backchannel_app, signing_key) -> None:
    """A session belongs to (client_id, issuer, subject); another caller gets 404.

    The SDK's owner check compares the authorization context rather than the
    token string, so this uses a different ``sub`` — a second token for the same
    subject is the same principal and is deliberately treated as the same owner.
    """
    owner = signing_key.sign(scope="notes:read notes:write", sub="u-123")
    other = signing_key.sign(scope="notes:read notes:write", sub="u-456")
    async with LifespanManager(backchannel_app):
        async with client_for(backchannel_app, owner) as client:
            opened = await open_session(client)
        async with client_for(backchannel_app, other) as client:
            response = await client.post(
                "/mcp",
                json=rpc("tools/list"),
                headers={
                    "mcp-session-id": opened["session"],
                    "mcp-protocol-version": BACKCHANNEL_PROTOCOL_VERSION,
                },
            )

    assert response.status_code == 404


async def test_a_disallowed_host_is_still_refused(backchannel_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(backchannel_app):
        async with client_for(backchannel_app, token) as client:
            opened = await open_session(client)
        async with client_for(backchannel_app, token, host="evil.example.com") as client:
            response = await client.post(
                "/mcp",
                json=rpc("tools/list"),
                headers={"mcp-session-id": opened["session"]},
            )

    assert response.status_code == 421


async def test_scope_is_enforced_from_the_body_without_routing_headers(
    backchannel_app, signing_key
) -> None:
    """A legacy client need not send ``Mcp-Method`` / ``Mcp-Name``.

    If the scope check had moved to those headers, this request would reach the
    tool. It must be answered 403 with the missing scope named, exactly as on
    the modern path.
    """
    reader = signing_key.sign(scope="notes:read")
    async with LifespanManager(backchannel_app), client_for(backchannel_app, reader) as client:
        opened = await open_session(client)
        response = await client.post(
            "/mcp",
            json=rpc("tools/call", {"name": "add_note", "arguments": {"title": "nope"}}),
            headers={"mcp-session-id": opened["session"]},
        )

    assert response.status_code == 403, response.text
    assert 'scope="notes:write"' in response.headers["www-authenticate"]


async def test_an_oversized_post_is_still_refused(backchannel_app, signing_key) -> None:
    """The body cap is still re-imposed before the SDK, in this mode too."""
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(backchannel_app), client_for(backchannel_app, token) as client:
        response = await client.post("/mcp", content=b"x" * 200_000)

    assert response.status_code == 413


async def test_deleting_the_session_ends_it(backchannel_app, signing_key) -> None:
    token = signing_key.sign(scope="notes:read notes:write")
    async with LifespanManager(backchannel_app), client_for(backchannel_app, token) as client:
        opened = await open_session(client)
        deleted = await client.delete("/mcp", headers={"mcp-session-id": opened["session"]})
        after = await client.post(
            "/mcp",
            json=rpc("tools/list"),
            headers={
                "mcp-session-id": opened["session"],
                "mcp-protocol-version": BACKCHANNEL_PROTOCOL_VERSION,
            },
        )

    assert deleted.status_code in (200, 204)
    assert after.status_code == 404


# -- the reason the mode exists ------------------------------------------


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@contextlib.asynccontextmanager
async def live_server(app: Any):
    """A real HTTP listener around *app*, on a loopback ephemeral port.

    The in-process ASGI transport buffers a response until the application
    returns. An SSE response does not return while the tool is waiting for an
    answer, so an elicitation round trip cannot be driven through it at all — it
    deadlocks on the very feature under test. A real socket is the honest way to
    exercise a back channel.
    """
    port = free_port()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        log_config=None,
        access_log=False,
        lifespan="on",
    )
    server = uvicorn.Server(config)
    # pytest owns the process's signal handlers; uvicorn's own are for `serve`.
    server.capture_signals = lambda: contextlib.nullcontext()  # type: ignore[method-assign]
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(200):
            if server.started:
                break
            await asyncio.sleep(0.05)
        else:  # pragma: no cover - a startup failure is not a test result
            raise RuntimeError("uvicorn did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


async def test_a_url_elicitation_reaches_the_client_and_returns(
    fake_jwks: FakeJwks, clock: Any, signing_key: SigningKey
) -> None:
    """The tool suspends, the client callback answers, the tool reads the action.

    All three actions in one session, which also pins the reuse the transport
    exists for: the same ``Mcp-Session-Id`` carries every tool call.
    """
    config, verifier, server = make_parts(fake_jwks, clock)
    app = make_app(config, verifier, server, backchannel=True, transport_security=LIVE_SECURITY)
    token = signing_key.sign(scope="notes:read notes:write")
    expected = ["accept", "decline", "cancel"]
    answers = iter(expected)
    seen: list[types.ElicitRequestParams] = []

    async def answer(
        context: ClientRequestContext, params: types.ElicitRequestParams
    ) -> types.ElicitResult:
        seen.append(params)
        return types.ElicitResult(action=next(answers))

    async with live_server(app) as base:
        async with httpx2.AsyncClient(
            trust_env=False, headers={"authorization": f"Bearer {token}"}
        ) as http:
            async with streamable_http_client(f"{base}/mcp", http_client=http) as (read, write):
                async with ClientSession(read, write, elicitation_callback=answer) as session:
                    await session.initialize()
                    assert session.protocol_version == BACKCHANNEL_PROTOCOL_VERSION
                    for action in expected:
                        result = await session.call_tool("ask_for_link", {})
                        assert result.content[0].text == action  # type: ignore[union-attr]

    assert len(seen) == len(expected)
    for params in seen:
        assert isinstance(params, types.ElicitRequestURLParams)
        assert params.mode == "url"
        assert params.url == "https://links.example.com/review"
        assert params.elicitation_id == "link-1"


# -- the helpers the document builder and the challenge share -------------


def test_the_scope_challenge_names_the_metadata_document() -> None:
    config = ServiceConfig(
        resource=RESOURCE, scopes=["notes:read"], tool_scopes={"t": "notes:read"}
    )

    assert protected_resource_metadata_url(config) in scope_challenge(config, "notes:read")
    assert parse_bearer("Bearer abc") == "abc"
