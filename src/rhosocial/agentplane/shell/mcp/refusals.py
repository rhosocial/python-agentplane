# src/rhosocial/agentplane/shell/mcp/refusals.py

"""How one refusal is spelled to an MCP client.

The SDK offers two channels and they are not interchangeable:

* **A tool result with ``isError: True``** — "this call failed, and the model
  should read why and correct itself". It can carry ``structuredContent``
  alongside its text blocks, which ``convert_result`` passes through untouched
  when the tool returns a ``CallToolResult`` itself, so the payload survives the
  SDK instead of being re-encoded into prose.
* **A JSON-RPC error** (``MCPError``) — "the protocol exchange failed". A tool's
  anticipated refusal must not use it: the SDK's dispatcher turns a
  ``MCPError`` into a top-level error object rather than an ``isError`` result,
  and a client library that reads ``IsError`` would report a broken tool
  instead of a refusal it can act on. Resource reads have no ``isError`` channel
  at all, so there the protocol error's ``data`` is the only place a payload
  can live; ``read_resource`` already answers ``MCPError`` today.

So both spellings exist here, one per channel, and both put the *same* object on
the wire: :meth:`~rhosocial.agentplane.errors.Refusal.to_dict`. Text is kept for
the clients that only print it — one sentence, exactly what a CLI's human mode
prints — but nothing machine-readable is ever encoded *inside* that sentence.
"""

from __future__ import annotations

from mcp.shared.exceptions import MCPError
from mcp_types import INTERNAL_ERROR, INVALID_PARAMS, CallToolResult, TextContent

from ...errors import AgentplaneError, ErrorFamily, Refusal


class McpRefusal:
    """The MCP projection of a :class:`~rhosocial.agentplane.errors.Refusal`."""

    @classmethod
    def tool_result(cls, exc: AgentplaneError) -> CallToolResult:
        """A tool's refusal as the SDK's ``isError`` result."""
        return cls.from_refusal(Refusal.of(exc))

    @classmethod
    def from_refusal(cls, refusal: Refusal) -> CallToolResult:
        """The strongest shape the SDK supports: structured content on an error.

        ``content`` is one human sentence so a text-only client loses nothing
        an earlier release gave it; ``structuredContent`` is the full object
        (code, family, message, details) for the client that decodes it. No
        output schema is published for these tools, so the SDK accepts the
        payload as-is instead of validating it against a return annotation.
        """
        return CallToolResult(
            content=[TextContent(type="text", text=refusal.sentence())],
            structured_content=refusal.to_dict(),
            is_error=True,
        )

    @classmethod
    def unknown_tool(cls, name: str) -> CallToolResult:
        """The SDK's own "no such tool" answer, given this framework's shape."""
        return cls.from_refusal(
            Refusal.of_text(
                "unknown_tool",
                ErrorFamily.NOT_FOUND,
                f"unknown tool {name}",
                details={"tool": name},
            )
        )

    @classmethod
    def invalid_arguments(cls, tool: str, fields: list[str]) -> CallToolResult:
        """Arguments that do not match the tool's published ``inputSchema``.

        Field *names* only: the rejected values are the caller's data, and the
        SDK is deliberately just as quiet about them in its own log line.
        """
        return cls.from_refusal(
            Refusal.of_text(
                "validation_error",
                ErrorFamily.VALIDATION,
                f"the arguments do not match the input schema of {tool}",
                details={"tool": tool, "fields": fields},
            )
        )

    @classmethod
    def resource_error(cls, exc: AgentplaneError, uri: str) -> MCPError:
        """A resource read's refusal, as the protocol error that channel has."""
        return cls.protocol_error(Refusal.of(exc), uri=uri)

    @classmethod
    def protocol_error(cls, refusal: Refusal, *, uri: str) -> MCPError:
        """The JSON-RPC error object, with the refusal in ``data``.

        The code stays in the SDK's own vocabulary — ``-32602`` for something
        that does not exist, ``-32603`` for everything else — because a client
        that already branches on those keeps working; the family in ``data``
        says what a JSON-RPC code cannot.
        """
        payload = refusal.to_dict()
        payload["uri"] = uri
        code = INVALID_PARAMS if refusal.family is ErrorFamily.NOT_FOUND else INTERNAL_ERROR
        return MCPError(code=code, message=refusal.sentence(), data=payload)
