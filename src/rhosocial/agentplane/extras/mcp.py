# src/rhosocial/agentplane/extras/mcp.py

"""The official ``mcp`` SDK implementation of ``McpDiscoveryPort``.

Core stays dependency-free: the SDK is imported lazily, inside the operation
that needs it, so importing this module (or ``assist``) never imports ``mcp``.
Each discovery opens a short-lived connection, lists the tools, and closes it.

Only the asynchronous client is implemented because the MCP SDK itself only
offers one; there is no synchronous track to pair with.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncIterator, Mapping
from typing import Any

from ..assist.mcp import (
    McpServerSpec,
    McpToolDeclaration,
    McpTransport,
)
from ..errors import ValidationError

__all__ = ["SdkMcpDiscovery"]


class SdkMcpDiscovery:
    """Discover MCP tools over stdio, Streamable HTTP or SSE.

    ``timeout_seconds`` bounds one whole discovery: connect, initialize, list
    and close. Connections are per operation, never kept open between calls;
    a long-lived stream belongs to the shell, not to discovery.

    Secret values are read from this process's environment at connection
    time, by the names the server spec declares (``env_names`` for stdio,
    ``authorization_env`` for HTTP); the spec itself stores only the names.
    """

    #: A server that keeps returning a next cursor cannot grow the list forever.
    MAX_TOOL_PAGES = 20

    def __init__(
        self,
        *,
        timeout_seconds: float = 30.0,
        client_name: str = "agentplane",
        client_version: str = "1.0",
        environment: Mapping[str, str] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValidationError("mcp discovery timeout must be positive")
        if not client_name or not client_version:
            raise ValidationError("mcp discovery client name and version must be non-empty")
        self.timeout_seconds = float(timeout_seconds)
        self.client_name = client_name
        self.client_version = client_version
        self.environment_values = dict(environment or {})

    async def list_tools(self, server: McpServerSpec) -> tuple[McpToolDeclaration, ...]:
        """List one server's tools over a short-lived, timed connection."""
        if not server.enabled:
            raise ValidationError(f"MCP server {server.name!r} is disabled")
        return await asyncio.wait_for(self.discover(server), timeout=self.timeout_seconds)

    async def discover(self, server: McpServerSpec) -> tuple[McpToolDeclaration, ...]:
        """The body of :meth:`list_tools`; the caller applies the timeout."""
        async with self.open_session(server) as session:
            return await self.read_tools(server, session)

    async def read_tools(
        self, server: McpServerSpec, session: Any
    ) -> tuple[McpToolDeclaration, ...]:
        """Read every page of the server's tool list into declarations."""
        declarations: list[McpToolDeclaration] = []
        params: dict[str, Any] | None = None
        for _ in range(self.MAX_TOOL_PAGES):
            result = await session.list_tools(params=params)
            for tool in result.tools:
                declarations.append(
                    McpToolDeclaration(
                        server=server.name,
                        name=tool.name,
                        description=tool.description or "",
                        input_schema=tool.inputSchema,
                        required_scope=server.required_scope,
                    )
                )
            cursor = getattr(result, "nextCursor", None)
            if not cursor:
                return tuple(declarations)
            params = {"cursor": cursor}
        return tuple(declarations)

    @contextlib.asynccontextmanager
    async def open_session(self, server: McpServerSpec) -> AsyncIterator[Any]:
        """An initialized ``ClientSession`` over a fresh transport connection."""
        from mcp import ClientSession

        async with self.open_transport(server) as (read_stream, write_stream):
            async with ClientSession(
                read_stream,
                write_stream,
                read_timeout_seconds=self.timeout_seconds,
                client_info=self.client_info(),
            ) as session:
                await session.initialize()
                yield session

    def client_info(self) -> Any:
        """The SDK's implementation descriptor sent during initialize."""
        from mcp import Implementation

        return Implementation(name=self.client_name, version=self.client_version)

    @contextlib.asynccontextmanager
    async def open_transport(self, server: McpServerSpec) -> AsyncIterator[tuple[Any, Any]]:
        """Open the transport the spec declares and yield its stream pair."""
        if server.transport is McpTransport.STDIO:
            from mcp import StdioServerParameters, stdio_client

            command = server.command
            if command is None:
                raise ValidationError("a stdio MCP server needs a command")
            parameters = StdioServerParameters(
                command=command,
                args=list(server.args),
                env=self.environment(server),
            )
            async with stdio_client(parameters) as streams:
                yield streams
            return
        url = server.url
        if url is None:
            raise ValidationError(f"an {server.transport.value} MCP server needs a url")
        if server.transport is McpTransport.STREAMABLE_HTTP:
            from mcp.client.streamable_http import streamable_http_client

            async with self.http_client(server) as client:
                async with streamable_http_client(url, http_client=client) as streams:
                    yield streams
            return
        from mcp.client.sse import sse_client

        async with sse_client(
            url,
            headers=self.headers(server),
            timeout=self.timeout_seconds,
            sse_read_timeout=self.timeout_seconds,
        ) as streams:
            yield streams

    @contextlib.asynccontextmanager
    async def http_client(self, server: McpServerSpec) -> AsyncIterator[Any]:
        """The HTTP client for a Streamable HTTP server, with its headers.

        ``httpx2`` ships as a dependency of the ``mcp`` SDK; it is imported
        lazily like the SDK itself.
        """
        import httpx2

        async with httpx2.AsyncClient(
            headers=self.headers(server),
            timeout=httpx2.Timeout(self.timeout_seconds),
        ) as client:
            yield client

    def environment(self, server: McpServerSpec) -> dict[str, str]:
        """Forward only the named variables that exist in this process.

        The spec stores names, so a missing variable is simply absent; its
        value is never copied into a declaration or an error message.
        """
        names = list(server.env_names)
        if server.authorization_env is not None:
            names.append(server.authorization_env)
        environment: dict[str, str] = {}
        for name in names:
            value = self.environment_values.get(name)
            if value is not None:
                environment[name] = value
        return environment

    def headers(self, server: McpServerSpec) -> dict[str, str]:
        """The Authorization header for an HTTP server, from its named variable.

        A bare token gets the ``Bearer`` scheme; a value that already carries a
        scheme is used verbatim. An unset variable means no header, never an
        error: discovery then fails like any unauthenticated server.
        """
        if server.authorization_env is None:
            return {}
        value = self.environment_values.get(server.authorization_env, "").strip()
        if not value:
            return {}
        if " " in value:
            return {"Authorization": value}
        return {"Authorization": f"Bearer {value}"}
