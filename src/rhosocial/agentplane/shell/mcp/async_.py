# src/rhosocial/agentplane/shell/mcp/async_.py

"""MCP shell over the official ``mcp`` SDK v2 ``MCPServer``.

The shell publishes one tool per ``ActionSpec`` from ``spec.mcp``. The tool's
input schema is the protocol-neutral ``protocol_schema()``; the dynamic Pydantic
arg model exists only for the SDK's validation. Credentials arrive from the MCP
transport's auth context, never from tool arguments.
"""

from __future__ import annotations

from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase, FuncMetadata
from mcp_types import ToolAnnotations
from pydantic import Field, create_model

from ...actions import ActionSpec, McpBinding
from ...application.async_ import AsyncApplication
from ...context import ActionContext
from ...errors import AgentplaneError, ValidationError
from ...inputs import parse_input
from ...security.base import Principal
from ...views import render_view

_TOOL_NAME = "agentplane"


def mount(application: AsyncApplication, server: MCPServer) -> None:
    """Register every ActionSpec with an MCP binding as a tool."""
    if not hasattr(server, "_tool_manager"):
        raise TypeError("MCP shell requires an mcp.server.mcpserver.MCPServer")

    seen: set[str] = set()
    for mounted in application.actions:
        spec = mounted.spec
        if "mcp" not in spec.surfaces or spec.mcp is None:
            continue
        if spec.mcp.tool in seen:
            raise ValidationError(
                f"duplicate MCP tool {spec.mcp.tool!r}",
                details={"tool": spec.mcp.tool},
            )
        seen.add(spec.mcp.tool)
        tool = _build_tool(application, spec)
        server._tool_manager._tools[tool.name] = tool


def _build_tool(application: AsyncApplication, spec: ActionSpec) -> Tool:
    mcp = spec.mcp
    if mcp is None:
        raise ValidationError(f"action {spec.id!r} has no MCP binding")
    schema = _tool_schema(spec, mcp)
    args_model = _args_model(schema)
    annotations = _annotations(spec, mcp)
    return Tool(
        fn=_tool_fn(application, spec, mcp),
        name=mcp.tool,
        title=mcp.title,
        description=mcp.description or spec.summary or spec.id,
        parameters=schema,
        fn_metadata=FuncMetadata(arg_model=args_model),
        is_async=True,
        context_kwarg=None,
        annotations=annotations,
        meta={"agentplane_action": spec.id},
    )


def _tool_schema(spec: ActionSpec, mcp: McpBinding) -> dict[str, Any]:
    if spec.input is None:
        return {"type": "object", "properties": {}}
    schema = dict(spec.input.protocol_schema())
    sensitive = set(mcp.sensitive_fields)
    properties = dict(schema.get("properties", {}))
    required = [name for name in schema.get("required", []) if name not in sensitive]
    for name in sensitive:
        if name in schema.get("required", []):
            raise ValidationError(
                f"MCP tool {mcp.tool!r} requires sensitive field {name!r}; "
                "use REST/Web for that channel",
                details={"tool": mcp.tool, "field": name},
            )
        properties.pop(name, None)
    schema["properties"] = properties
    if required:
        schema["required"] = required
    else:
        schema.pop("required", None)
    return schema


def _args_model(schema: dict[str, Any]) -> type[ArgModelBase]:
    fields: dict[str, Any] = {}
    required = set(schema.get("required", []))
    for name, prop in schema.get("properties", {}).items():
        kind = str(prop.get("type", "string"))
        annotation: Any = {
            "string": str,
            "integer": int,
            "number": float,
            "boolean": bool,
            "array": list[Any],
            "object": dict[str, Any],
        }.get(kind, Any)
        if name in required:
            default: Any = ...
        else:
            default = prop.get("default")
        fields[name] = (annotation, Field(default, description=prop.get("description")))
    return create_model("AgentplaneToolArgs", __base__=ArgModelBase, **fields)


def _annotations(spec: ActionSpec, mcp: McpBinding) -> ToolAnnotations | None:
    read_only = mcp.read_only_hint
    if read_only is None:
        read_only = spec.effect == "read"
    open_world = mcp.open_world_hint
    if open_world is None:
        open_world = spec.effect == "external"
    idempotent = mcp.idempotent_hint
    if idempotent is None:
        idempotent = spec.is_idempotent
    return ToolAnnotations(
        title=mcp.title,
        read_only_hint=read_only,
        destructive_hint=mcp.destructive_hint,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )


def _tool_fn(application: AsyncApplication, spec: ActionSpec, mcp: McpBinding) -> Any:
    async def tool_fn(**kwargs: Any) -> Any:
        token = get_access_token()
        identity = _principal_from_token(token)
        credential = token.token if token is not None else None
        try:
            input_value = parse_input(spec.input, kwargs) if spec.input is not None else kwargs
        except AgentplaneError as exc:
            raise ToolError(f"{exc.code}: {exc}") from exc

        ctx = ActionContext(input=input_value, credential=credential, identity=identity)
        ctx.transport["name"] = "mcp"
        ctx.transport["mcp"] = {"tool": mcp.tool}
        ctx.transport["client_key"] = identity.subject if identity is not None else "mcp"
        try:
            result = await application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            raise ToolError(f"{exc.code}: {exc}") from exc
        return _payload(result)

    tool_fn.__name__ = _TOOL_NAME
    return tool_fn


def _principal_from_token(token: Any) -> Principal | None:
    if token is None:
        return None
    subject = token.subject or token.client_id or "unknown"
    return Principal(
        subject=str(subject),
        scopes=frozenset(token.scopes or ()),
        claims=dict(token.claims or {}),
    )


def _payload(result: Any) -> Any:
    payload = render_view(result)
    if isinstance(payload, (dict, list)):
        return payload
    return {"data": payload}
