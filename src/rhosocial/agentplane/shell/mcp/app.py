# src/rhosocial/agentplane/shell/mcp/app.py

"""Assembling the MCP transport into an ASGI application.

The order of the four layers is not a style preference — each one exists
because the layer inside it cannot do that job, and moving any of them breaks
something specific:

.. code-block:: text

    ResourceEndpoints      PRM document, /healthz
      └── ScopeEnforcement per-tool 403, from the request body
           └── ProtocolRevisionGate  400 unless the revision is 2026-07-28
                └── PrincipalResolution   resolve the projection, once per request
                     └── <the SDK's app>   401 + the auth ContextVar

**``ResourceEndpoints`` is outermost** because the metadata document and the
health probe are unauthenticated by necessity: a client that cannot read the
document cannot learn where to authenticate, and a load balancer needs the
probe to answer without a credential.

**``ScopeEnforcement`` is above the rest** because it already has the verified
credential in hand, and ``PrincipalResolution`` is cheaper when it can take the
resolution from the request-scope memo instead of verifying again.  Ordering it
the other way would still be correct and one verification slower.

**``ProtocolRevisionGate`` sits below the scope check and above everything that
reads a request**.  A version refusal is a property of the conversation, not of
the caller's permission, so it must not be dressed up as a 403 — and it has to
precede ``PrincipalResolution``, which would otherwise do a lookup to open a
projection for a request that was never going to be served.

**``PrincipalResolution`` is innermost of the four** because it is the last thing
that can fail before a tool runs, and a failure there — a valid credential
against a store that will not accept writes — is a 503, not a 401.  A load
balancer retries a 503 and gives up on a 401, and this request is worth retrying.

The SDK's app is left to produce **every** 401.  It is the only layer holding a
``WWW-Authenticate`` challenge that starts discovery, and duplicating it here
would mean two places to keep in step with RFC 6750.
"""

from __future__ import annotations

import logging
import math
import os
from collections.abc import Awaitable, Callable
from typing import Any

from ...errors import ConfigurationError
from ...security.config import HEALTH_PATH, MCP_PATH, PRM_PATH, ServiceConfig
from ...security.credentials import CredentialSource
from .middleware import (
    BACKCHANNEL_PROTOCOL_VERSION,
    MAX_BODY_BYTES,
    PrincipalResolution,
    ProtocolRevisionGate,
    ResourceEndpoints,
    ScopeEnforcement,
)

__all__ = [
    "build_asgi_app",
    "build_mcp_app",
    "auth_settings",
    "serve",
    "BindSettings",
    "DEFAULT_BIND_HOST",
    "DEFAULT_BIND_PORT",
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_SESSION_IDLE_TIMEOUT",
    "HEALTH_PATH",
    "PRM_PATH",
]

log = logging.getLogger(__name__)

#: Loopback, not ``0.0.0.0``.  A bearer token crosses this hop in a cleartext
#: header, so a service that binds to every interface without a TLS terminator
#: in front is publishing its users' credentials to the local network.  A
#: container that genuinely needs a wider bind sets it explicitly, in a
#: compose file, where the choice is visible.
DEFAULT_BIND_HOST = "127.0.0.1"
DEFAULT_BIND_PORT = 8000

#: The SDK's own default, restated here because a deployment enabling
#: :func:`build_mcp_app`'s ``backchannel`` mode inherits it as a capacity
#: decision: one session is one in-process server task plus its transports, and
#: nothing evicts a live session to make room.
DEFAULT_MAX_SESSIONS = 10_000

#: Thirty minutes, the SDK's default.  A session is what carries a
#: server-initiated request (a URL elicitation, for instance) back to the
#: client, so this has to outlast the longest tool call a client may leave
#: waiting.  The default clears a 600-second wait with room to spare; a service
#: whose tools wait longer than that must raise it, because an idle timeout is
#: measured from the last HTTP request, not from the tool's own deadline.
DEFAULT_SESSION_IDLE_TIMEOUT = 1800.0


def build_asgi_app(
    app: Any,
    *,
    config: ServiceConfig,
    verifier: CredentialSource,
    health: Callable[[], Awaitable[bool]] | None = None,
    mcp_path: str = MCP_PATH,
    max_body_bytes: int = MAX_BODY_BYTES,
    resolve_projection: bool = True,
    enforce_protocol_revision: bool = False,
) -> Any:
    """Wrap *app* — any ASGI application — in the four layers.

    :param enforce_protocol_revision: refuse requests that do not declare the
        2026-07-28 revision.  Off by default, and the default is a measured
        choice rather than a shrug: this shell targets 2026-07-28 and every
        Tier 1 SDK can speak it, but the agents embedding those SDKs are not
        there yet.  Claude Code 2.1.280 sends a legacy ``initialize`` *after* a
        successful ``server/discover`` from a modern-only server
        (anthropics/claude-code#96183), and the TypeScript SDK defaults to the
        2025 handshake with no probe unless a host opts into
        ``versionNegotiation: {mode: 'auto'}``.

        It also rejects *unauthenticated* clients, which is the sharper edge: a
        caller that has not yet learned the protocol version cannot present it,
        and answering 400 instead of 401 removes the ``WWW-Authenticate``
        challenge that OAuth discovery starts from.  Do not enable it until the
        agent fleet in front of the service is known to be modern.

        A parameter of the MCP assembly rather than a field of
        :class:`~rhosocial.agentplane.security.config.ServiceConfig`, because it
        says which handshake this transport speaks and neither that nor the
        service's scope vocabulary is what decides it.

    :param app: any ASGI application; normally
        ``MCPServer.streamable_http_app()``
    :param health: called on ``GET /healthz``.  Should touch the database — a
        probe that only reports "the process is up" keeps a container in the
        load balancer's rotation while it cannot answer a single tool call.
    :param max_body_bytes: the cap re-imposed on the request body.  The SDK's
        own cap runs *after* this layer, so without one here an
        unauthenticated caller could make the process buffer anything.
    :param resolve_projection: turn off only for a service that keeps no
        per-user projection row.  See
        :class:`~rhosocial.agentplane.shell.mcp.middleware.PrincipalResolution`.
    """
    return ResourceEndpoints(
        config,
        health=health,
        source=verifier,
        app=ScopeEnforcement(
            ProtocolRevisionGate(
                PrincipalResolution(app, verifier, resolve_projection=resolve_projection),
                enforce=enforce_protocol_revision,
            ),
            config=config,
            verifier=verifier,
            mcp_path=mcp_path,
            max_body_bytes=max_body_bytes,
        ),
    )


def auth_settings(issuer: str, resource: str) -> Any:
    """The ``AuthSettings`` an ``MCPServer`` must be constructed with.

    Two settings here look like omissions, and neither is:

    ``required_scopes=[]``
        The SDK's requirement is all-or-nothing, so a read-only token would be
        refused from the read tools as well.  :class:`ScopeEnforcement` checks
        per tool instead.

    ``validate_token_resource=False``
        The SDK compares ``AccessToken.resource`` with *hierarchical* matching —
        a token for a parent path satisfies a child.  This framework's verifier
        already checked ``aud`` exactly, which is stricter, so a second
        comparison would only widen what has already been narrowed.

    The issuer and the resource server URL are still set, because the SDK needs
    the latter to build the ``resource_metadata`` URL in its 401 challenge —
    which is how a client discovers the authorization server at all.

    :param issuer: the authorization server, from
        :class:`~rhosocial.agentplane.security.config.OAuthConfig`.
    :param resource: this service's public URL, from
        :class:`~rhosocial.agentplane.security.config.ServiceConfig`.  Two
        parameters rather than one config because they come from the two: a
        service whose credential source is a table of its own tokens has a
        resource URL and no issuer, and passing one object would make it supply
        a field that does not exist for it.

    ::

        server = MCPServer(
            name="notes",
            auth=auth_settings(oauth.issuer, config.resource),
            token_verifier=verifier,
        )
    """
    from mcp.server.auth.settings import AuthSettings
    from pydantic import AnyHttpUrl

    # ``OAuthConfig`` already refused a non-https issuer and the service config
    # already holds a URL string; pydantic's own validation here is therefore a
    # second opinion, not a check. It is still done because AuthSettings is
    # typed to take URLs and constructing the type is the honest way to satisfy
    # that rather than casting.
    return AuthSettings(
        issuer_url=AnyHttpUrl(issuer),
        resource_server_url=AnyHttpUrl(resource),
        required_scopes=[],
        validate_token_resource=False,
    )


def build_mcp_app(
    server: Any,
    *,
    config: ServiceConfig,
    verifier: CredentialSource,
    mcp_path: str = MCP_PATH,
    json_response: bool = False,
    resolve_projection: bool = True,
    enforce_protocol_revision: bool = False,
    backchannel: bool = False,
    max_sessions: int | None = DEFAULT_MAX_SESSIONS,
    session_idle_timeout: float | None = DEFAULT_SESSION_IDLE_TIMEOUT,
    **kwargs: Any,
) -> Any:
    """:func:`build_asgi_app` around a configured ``MCPServer``.

    *server* must already have been built with
    ``auth=auth_settings(issuer, resource), token_verifier=verifier``.  The SDK
    reads both off the constructor, not off :meth:`streamable_http_app`, so they
    cannot be supplied here — and this function checks rather than assumes,
    because an ``MCPServer`` built without them serves its tools to **everyone**
    and says nothing.  That is not a failure mode worth discovering in
    production.

    The default transport is **Streamable HTTP at protocol revision
    2026-07-28**: no sessions, no ``Mcp-Session-Id`` header, no ``initialize``
    handshake and no standalone GET stream.  ``stateless_http`` is therefore
    passed as ``True`` unless ``backchannel`` is on, but the reason is worth
    stating precisely, because it is *not* that the flag turns on 2026-07-28: a
    2026-07-28 request is served statelessly whichever value is set.  The flag
    decides only whether the SDK keeps a session table and an event store — and
    revision 2026-07-28 has use for neither, so keeping that machinery would
    mean holding ``max_sessions`` and a ``session_idle_timeout`` for sessions
    that a modern client never opens.

    ``backchannel=True`` is the deliberate, local exception.  A server-initiated
    request — ``elicitation/create``, ``sampling/createMessage``, ``roots/list``
    — can only travel back to the client on a live session: the 2026-07-28
    single exchange is one-way and raises ``NoBackChannelError``.  Enabling this
    flag therefore selects the **2025-era stateful transport**
    (``stateless_http=False``, ``json_response=False``, ``Mcp-Session-Id``, the
    ``initialize`` handshake, a standalone GET stream) and replaces
    ``server/discover`` with a handler that advertises only
    :data:`~rhosocial.agentplane.shell.mcp.middleware.BACKCHANNEL_PROTOCOL_VERSION`.
    Advertising the modern revision here would be a lie with a cost: a client
    that reads it picks the single-exchange path and loses the back channel it
    just asked for.

    Two combinations are refused rather than guessed at:

    * ``json_response=True`` drops the request-scoped SSE stream, which is the
      channel a server-initiated request rides on while a tool call is in
      flight.  The session would exist and the back channel would not.
    * ``enforce_protocol_revision=True`` refuses every revision but 2026-07-28,
      including the ``2025-11-25`` requests this mode exists to serve.

    Enabling it changes the deployment's shape, not just a flag: sessions live
    in this process, so a multi-worker deployment needs sticky routing (or one
    worker), a proxy must not buffer the GET/POST SSE streams, and a session's
    ``max_sessions`` and ``session_idle_timeout`` are memory and liveness
    budgets in their own right.

    A 2025-era client may complete the handshake even with this flag off,
    because the SDK answers it.  That is the SDK being accommodating rather
    than a contract offered here: without ``backchannel=True`` this shell
    neither tests nor promises the pre-2026 transport.

    :param backchannel: enable the 2025-era stateful transport and the
        server-initiated request channel.  Off by default, and off means the
        behaviour above is unchanged.
    :param max_sessions: concurrent stateful sessions before an admission is
        refused with ``503``.  ``None`` removes the cap.  Only used when
        *backchannel* is on; ignored (and not passed to the SDK) otherwise.
    :param session_idle_timeout: seconds without an HTTP request before a stateful
        session is discarded.  ``None`` keeps sessions until the client deletes
        them.  Only used when *backchannel* is on.  Must outlast the longest
        tool call that is waiting on the client.
    :param resolve_projection: turn off only for a service that keeps no
        per-user projection row.  See
        :class:`~rhosocial.agentplane.shell.mcp.middleware.PrincipalResolution`.
    """
    settings = getattr(server, "settings", None)
    if getattr(settings, "auth", None) is None:
        raise ConfigurationError(
            "this MCPServer has no auth settings, so it would serve every tool "
            "to every caller. Construct it with "
            "auth=auth_settings(issuer, config.resource), token_verifier=verifier."
        )

    if backchannel:
        if json_response:
            raise ConfigurationError(
                "backchannel=True cannot be combined with json_response=True: a "
                "JSON response has no request-scoped stream, so a server-initiated "
                "request during a tool call would have nowhere to go."
            )
        if enforce_protocol_revision:
            raise ConfigurationError(
                "backchannel=True cannot be combined with enforce_protocol_revision=True: "
                "the gate refuses the 2025-11-25 handshake this transport negotiates."
            )
        if "stateless_http" in kwargs:
            raise ConfigurationError(
                "backchannel=True selects the transport shape; do not pass "
                "stateless_http as well."
            )
        _check_session_budget(max_sessions, session_idle_timeout)
        _install_backchannel_discover(server)

    extra_transport: dict[str, Any] = {}
    if backchannel:
        extra_transport["max_sessions"] = max_sessions
        extra_transport["session_idle_timeout"] = session_idle_timeout

    inner = server.streamable_http_app(
        streamable_http_path=mcp_path,
        json_response=False if backchannel else json_response,
        stateless_http=not backchannel,
        **extra_transport,
        **kwargs,
    )
    return build_asgi_app(
        inner,
        config=config,
        verifier=verifier,
        mcp_path=mcp_path,
        resolve_projection=resolve_projection,
        enforce_protocol_revision=enforce_protocol_revision,
    )


def _check_session_budget(max_sessions: int | None, session_idle_timeout: float | None) -> None:
    """Refuse a session budget the SDK would accept but the caller cannot mean.

    The SDK raises ``ValueError`` for these; they are configuration mistakes, so
    they are reported as one.  A zero or negative limit is not "unlimited" — it
    is a deployment that accepts no session at all, which would look like a
    client bug from the outside.
    """
    if max_sessions is not None and max_sessions <= 0:
        raise ConfigurationError(
            "max_sessions must be a positive number of sessions or None; " f"got {max_sessions!r}."
        )
    if session_idle_timeout is not None and not (
        math.isfinite(session_idle_timeout) and session_idle_timeout > 0
    ):
        raise ConfigurationError(
            "session_idle_timeout must be a positive, finite number of seconds "
            f"or None; got {session_idle_timeout!r}."
        )


def _install_backchannel_discover(server: Any) -> None:
    """Make ``server/discover`` advertise the legacy revision and nothing else.

    Clients probe this before choosing a transport.  A result that lists
    2026-07-28 invites the single-exchange path, which has no back channel —
    the opposite of what ``backchannel=True`` asked for.  So the handler is
    replaced with one that advertises only the revision this transport
    negotiates.

    Replacing it is the SDK's documented override
    (``Server.add_request_handler``), not a patch: the modern entry still
    dispatches the probe, and the answer stays a legal ``DiscoverResult`` with
    the server's real capabilities for the legacy era.

    Unlike the default handler, this one is derived for
    :data:`~rhosocial.agentplane.shell.mcp.middleware.BACKCHANNEL_PROTOCOL_VERSION`
    rather than for the requesting (modern) protocol version: ``listChanged``
    and ``resources.subscribe`` differ between the eras, and advertising the
    modern derivation to a legacy peer describes a wire that peer will never
    use.
    """
    from mcp import types

    target = _request_handler_target(server)

    async def discover(ctx: Any, params: Any) -> Any:
        return types.DiscoverResult(
            supported_versions=[BACKCHANNEL_PROTOCOL_VERSION],
            capabilities=target.get_capabilities(protocol_version=BACKCHANNEL_PROTOCOL_VERSION),
            instructions=target.instructions,
        )

    target.add_request_handler("server/discover", types.RequestParams, discover)


def _request_handler_target(server: Any) -> Any:
    """The object that owns the request-handler table.

    ``MCPServer`` wraps a low-level ``Server`` and exposes no public
    ``add_request_handler`` of its own, so the documented override path is one
    attribute down.  A bare low-level ``Server`` is accepted too, which keeps
    this usable by a caller that assembles the SDK pieces itself.
    """
    lowlevel = getattr(server, "_lowlevel_server", None)
    if lowlevel is not None:
        return lowlevel
    if hasattr(server, "add_request_handler"):
        return server
    raise ConfigurationError(
        "backchannel=True needs an MCPServer (or the SDK's low-level Server) so "
        "server/discover can be answered; got "
        f"{type(server).__name__}."
    )


class BindSettings:
    """Where to listen, and how many workers.

    Loopback by default; see :data:`DEFAULT_BIND_HOST` for why that is not
    ``0.0.0.0``.

    :param workers: uvicorn processes.  One worker is one event loop on one
        core, so this is the throughput ceiling.  It is also multiplied by each
        worker's own connection pool when sizing the database.
    """

    __slots__ = ("host", "port", "workers", "log_level")

    def __init__(
        self,
        host: str | None = None,
        port: int | None = None,
        workers: int | None = None,
        log_level: str | None = None,
    ) -> None:
        self.host = host or os.environ.get("MCP_BIND_HOST") or DEFAULT_BIND_HOST
        raw_port = port or os.environ.get("MCP_BIND_PORT") or DEFAULT_BIND_PORT
        self.port = int(raw_port)
        self.workers = int(workers or os.environ.get("MCP_WORKERS") or 1)
        self.log_level = log_level or os.environ.get("MCP_LOG_LEVEL") or "INFO"

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"BindSettings({self.host!r}, {self.port}, workers={self.workers})"


def serve(app: Any, settings: BindSettings | None = None, **kwargs: Any) -> None:
    """Run *app* under uvicorn.

    A thin wrapper so a service's entry point is one import, and so the
    loopback default is a property of this framework rather than something each
    service has to remember.  ``uvicorn`` is imported here rather than at module
    scope: it is a deployment concern, not a dependency of the shell.
    """
    import uvicorn

    bind = settings or BindSettings()
    uvicorn.run(
        app,
        host=bind.host,
        port=bind.port,
        log_level=bind.log_level.lower(),
        **kwargs,
    )
