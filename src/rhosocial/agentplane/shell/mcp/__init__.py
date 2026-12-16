# src/rhosocial/agentplane/shell/mcp/__init__.py

"""MCP shell (async only).

The official ``mcp`` SDK v2 ``MCPServer`` is the kernel. Two layers sit on it:

* :mod:`.async_` — the tool/resource binding of an ``AsyncApplication``
  (``mount``): one MCP tool per ``ActionSpec``;
* :mod:`.app` / :mod:`.middleware` / :mod:`.metadata` — the transport assembly:
  authentication, per-tool scope enforcement, the RFC 9728 document and the
  optional back-channel session mode.

There is no synchronous twin: the SDK's servers and sessions are asyncio, so a
sync MCP transport would be a second implementation with nothing to run it.
"""

from __future__ import annotations

from .app import (
    DEFAULT_BIND_HOST,
    DEFAULT_BIND_PORT,
    DEFAULT_MAX_SESSIONS,
    DEFAULT_SESSION_IDLE_TIMEOUT,
    BindSettings,
    auth_settings,
    build_asgi_app,
    build_mcp_app,
    serve,
)
from .metadata import (
    protected_resource_metadata,
    protected_resource_metadata_url,
    resource_metadata_challenge,
    scope_challenge,
)
from .middleware import (
    BACKCHANNEL_PROTOCOL_VERSION,
    PROTOCOL_REVISION,
    PrincipalResolution,
    ProtocolRevisionGate,
    ResourceEndpoints,
    ScopeEnforcement,
    parse_bearer,
)

__all__ = [
    # assembly
    "build_mcp_app",
    "build_asgi_app",
    "auth_settings",
    "serve",
    "BindSettings",
    "DEFAULT_BIND_HOST",
    "DEFAULT_BIND_PORT",
    "DEFAULT_MAX_SESSIONS",
    "DEFAULT_SESSION_IDLE_TIMEOUT",
    # middleware
    "ScopeEnforcement",
    "PrincipalResolution",
    "ProtocolRevisionGate",
    "ResourceEndpoints",
    "PROTOCOL_REVISION",
    "BACKCHANNEL_PROTOCOL_VERSION",
    "parse_bearer",
    # metadata
    "protected_resource_metadata",
    "protected_resource_metadata_url",
    "resource_metadata_challenge",
    "scope_challenge",
]
