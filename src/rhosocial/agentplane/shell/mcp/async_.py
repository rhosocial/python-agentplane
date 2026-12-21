# src/rhosocial/agentplane/shell/mcp/async_.py

"""MCP shell over the official ``mcp`` SDK v2 ``MCPServer``.

The shell publishes one tool per ``ActionSpec`` from ``spec.mcp``. The tool's
input schema is the protocol-neutral ``protocol_schema()``; the dynamic Pydantic
arg model exists only for the SDK's validation. Credentials arrive from the MCP
transport's auth context, never from tool arguments.
"""

from __future__ import annotations

import uuid
from typing import Any

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase, FuncMetadata
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp_types import CONNECTION_CLOSED, ToolAnnotations
from pydantic import ConfigDict, Field, create_model

from ...actions import ActionSpec, McpBinding
from ...application.async_ import AsyncApplication
from ...context import ActionContext
from ...errors import (
    AgentplaneError,
    ElicitationInvalidResponse,
    ElicitationUnavailable,
    UnsupportedSurface,
    ValidationError,
)
from ...inputs import parse_input, schema_type
from ...security.base import Principal
from ...security.delegated.base import ELICITATION_ACTIONS
from ...surfaces.projection import mcp_tool_schema, output_schema
from ...views import render_view

_TOOL_NAME = "agentplane"

#: Keyword under which the SDK injects its ``Context`` into every tool call.
MCP_CONTEXT_KWARG = "mcp_context"

#: Separates this process's conversations from those of a previous run. A
#: session is only meaningful while the process that owns it lives, so the
#: identity is scoped by a value that is never reused after a restart.
_PROCESS_ID = uuid.uuid4().hex


def _conversation_id(context: Any) -> str:
    """An opaque, process-scoped name for the conversation behind ``context``.

    Neither the SDK's session object nor the server context exposes a public
    session id on every transport, but a stateful connection is one live object
    shared by every request on that session. Its object id is therefore stable
    for the session's lifetime and never shared by a concurrent one, and the
    process prefix keeps a restarted process from matching a record written
    before it started. Empty when there is no conversation to name (stdio).
    """
    session = getattr(context, "session", None)
    public_id = getattr(context, "session_id", None) or getattr(session, "session_id", None)
    if public_id:
        return f"{_PROCESS_ID}:{public_id}"
    connection = getattr(session, "_connection", None)
    if connection is None:
        return ""
    return f"{_PROCESS_ID}:{id(connection)}"


class _SdkElicitation:
    """Expose the SDK's URL elicitation as the action layer's capability."""

    def __init__(self, context: Any) -> None:
        self._context = context

    @property
    def session(self) -> str:
        """The conversation this capability belongs to, or ``""`` when unnamed."""
        try:
            return _conversation_id(self._context)
        except Exception:  # noqa: BLE001 - an unnamed conversation notifies nobody
            return ""

    @property
    def supports_url(self) -> bool:
        """Whether the client can be asked right now, not merely whether it can.

        A capability is a declaration; delivering ``elicitation/create`` mid
        call needs a back channel as well. Treating the declaration alone as
        permission would walk every stateless request into a ``NoBackChannel``
        failure that could have been predicted for free.
        """
        try:
            session = self._context.session
            capabilities = session.client_capabilities
            if not getattr(session, "can_send_request", False):
                return False
        except Exception:  # noqa: BLE001 - an unknown client is "unsupported"
            return False
        elicitation = getattr(capabilities, "elicitation", None)
        return getattr(elicitation, "url", None) is not None

    async def url(self, message: str, url: str, elicitation_id: str) -> str:
        """Ask the host to present ``url``; return one of the known actions."""
        try:
            result = await self._context.elicit_url(
                message=message, url=url, elicitation_id=elicitation_id
            )
        except NoBackChannelError as exc:
            raise ElicitationUnavailable(str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - classified below
            if _session_unavailable(exc):
                # The session was closed out from under the call (the client
                # disappeared, or a proxy ended the stream). That is the same
                # *expected* shape as "this transport has no back channel":
                # nobody can answer, so the caller falls back to showing the
                # URL, and it must not leave a stack trace in the log where an
                # operator would read it as a defect in this process.
                raise ElicitationUnavailable(f"the MCP session is no longer usable: {exc}") from exc
            raise
        action = getattr(result, "action", None)
        value = getattr(action, "value", action)
        if not isinstance(value, str) or value not in ELICITATION_ACTIONS:
            raise ElicitationInvalidResponse(
                f"the host answered {action!r}; expected one of {ELICITATION_ACTIONS}"
            )
        return value

    async def complete(self, elicitation_id: str) -> None:
        await self._context.session.send_elicit_complete(elicitation_id)


def _session_unavailable(exc: BaseException) -> bool:
    """Whether *exc* means "this conversation is over", not "this code is wrong".

    Three signals, all raised by the SDK's peer when the transport underneath it
    is gone rather than by anything this process did:

    * an ``MCPError`` carrying ``CONNECTION_CLOSED`` — what the JSON-RPC
      dispatcher raises for a request sent after the peer closed;
    * ``anyio.ClosedResourceError`` / ``BrokenResourceError`` — the memory
      object streams a closed session leaves behind;
    * ``anyio.EndOfStream`` — the peer went away while a response was awaited.

    Anything else is a real defect and is deliberately not classified: a blanket
    ``except`` here would turn a bug in this module into "the client could not
    answer".
    """
    if isinstance(exc, MCPError):
        return exc.code == CONNECTION_CLOSED
    try:
        import anyio
    except ImportError:  # pragma: no cover - anyio ships with the MCP SDK
        return False
    return isinstance(
        exc, (anyio.ClosedResourceError, anyio.BrokenResourceError, anyio.EndOfStream)
    )


def mount(application: AsyncApplication, server: MCPServer) -> None:
    """Register every MCP-bound ActionSpec as a tool and/or a resource.

    An action that is reachable on another surface but has no MCP tool binding
    is registered as an explicit unsupported tool instead of being skipped, so
    a tool call answers ``unsupported_surface`` rather than "unknown tool".
    """
    if not hasattr(server, "_tool_manager"):
        raise TypeError("MCP shell requires an mcp.server.mcpserver.MCPServer")

    manifest = application.surface_manifest()
    seen_tools: set[str] = set()
    seen_resources: set[str] = set()
    for mounted in application.actions:
        spec = mounted.spec
        contract = manifest.action(spec.id)
        if contract is None:
            continue
        tool_binding = contract.binding("mcp")
        if tool_binding is not None:
            tool_name = tool_binding.name[0]
            if tool_name in seen_tools:
                raise ValidationError(
                    f"duplicate MCP tool {tool_name!r}",
                    details={"tool": tool_name},
                )
            seen_tools.add(tool_name)
            tool = (
                _build_unsupported_tool(spec, tool_name)
                if tool_binding.stub
                else _build_tool(application, spec)
            )
            server._tool_manager._tools[tool.name] = tool
        if spec.mcp_resource is not None:
            uri = spec.mcp_resource.uri
            if uri in seen_resources:
                raise ValidationError(
                    f"duplicate MCP resource {uri!r}",
                    details={"uri": uri},
                )
            seen_resources.add(uri)
            _register_resource(application, server, spec)


def _register_resource(
    application: AsyncApplication,
    server: MCPServer,
    spec: ActionSpec,
) -> None:
    """Register one URI-template resource whose handler dispatches the Action.

    The SDK matches the template's variables against the handler's signature,
    so the handler declares them explicitly through ``__signature__`` while the
    real implementation accepts ``**kwargs``.
    """

    from mcp.server.mcpserver.exceptions import ResourceError
    from mcp.shared.uri_template import UriTemplate

    binding = spec.mcp_resource
    if binding is None:  # pragma: no cover - guarded by the caller
        return
    params = tuple(UriTemplate.parse(binding.uri).variable_names)

    async def dispatch(raw: dict[str, Any]) -> Any:
        input_value = spec.input.from_protocol_data(raw) if spec.input is not None else raw
        token = get_access_token()
        identity = _principal_from_token(token)
        ctx = ActionContext(
            input=input_value,
            credential=token.token if token is not None else None,
            identity=identity,
        )
        ctx.transport["name"] = "mcp"
        ctx.transport["mcp"] = {"resource": binding.uri}
        ctx.transport["client_key"] = identity.subject if identity is not None else "mcp"
        try:
            return await application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            raise ResourceError(f"{exc.code}: {exc}") from exc

    # The SDK introspects the handler (and pydantic validates it), so the
    # parameters must be real: a ``__signature__`` override is not enough.
    namespace: dict[str, Any] = {
        "__name__": __name__,
        "_dispatch": dispatch,
        "Any": Any,
    }
    signature = ", ".join(f"{name}: str" for name in params)
    arguments = ", ".join(f"{name!r}: {name}" for name in params)
    exec(
        f"async def read_resource({signature}) -> Any:\n"
        f"    return await _dispatch({{{arguments}}})\n",
        namespace,
    )
    handler = namespace["read_resource"]
    server.resource(
        uri=binding.uri,
        name=binding.name,
        title=binding.title,
        description=binding.description,
        mime_type=binding.mime_type,
    )(handler)


def _build_tool(application: AsyncApplication, spec: ActionSpec) -> Tool:
    mcp = spec.mcp
    if mcp is None:
        raise ValidationError(f"action {spec.id!r} has no MCP binding")
    schema = mcp_tool_schema(spec, mcp)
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
        context_kwarg=MCP_CONTEXT_KWARG,
        annotations=annotations,
        meta=_tool_meta(spec),
    )


def _build_unsupported_tool(spec: ActionSpec, tool_name: str) -> Tool:
    """The MCP stub: an explicit "this surface does not carry the action".

    Its schema is deliberately open and empty: a stub never accepts data, and
    the MCP channel must not publish field names that a real MCP binding would
    have had to hide as sensitive.
    """
    schema: dict[str, Any] = {
        "type": "object",
        "properties": {},
        "additionalProperties": True,
    }

    async def tool_fn(**kwargs: Any) -> Any:
        exc = UnsupportedSurface(spec.id, "mcp")
        raise ToolError(f"{exc.code}: {exc}")

    tool_fn.__name__ = _TOOL_NAME
    return Tool(
        fn=tool_fn,
        name=tool_name,
        title=None,
        description=f"{spec.summary or spec.id} (not available as an MCP tool)",
        parameters=schema,
        fn_metadata=FuncMetadata(arg_model=_args_model(schema)),
        is_async=True,
        context_kwarg=None,
        annotations=_annotations(spec, None),
        meta=_tool_meta(spec),
    )


def _tool_meta(spec: ActionSpec) -> dict[str, Any]:
    meta: dict[str, Any] = {"agentplane_action": spec.id}
    output = output_schema(spec)
    if output:
        meta["agentplane_output"] = output
    return meta


class _OpenArgs(ArgModelBase):
    """Arg model for schemas that allow additional properties.

    The SDK validates raw arguments against this model and then asks for
    ``model_dump_one_level()``; undeclared fields live in Pydantic's extras,
    which that method would drop. Keep them so a tool whose input schema says
    ``additionalProperties: true`` actually receives the extra arguments.
    """

    model_config = ConfigDict(arbitrary_types_allowed=True, extra="allow")

    def model_dump_one_level(self) -> dict[str, Any]:
        kwargs = super().model_dump_one_level()
        for name, value in (self.__pydantic_extra__ or {}).items():
            kwargs.setdefault(name, value)
        return kwargs


def _args_model(schema: dict[str, Any]) -> type[ArgModelBase]:
    fields: dict[str, Any] = {}
    required = set(schema.get("required", []))
    for name, prop in schema.get("properties", {}).items():
        kind = schema_type(prop)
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
    base = _OpenArgs if schema.get("additionalProperties") else ArgModelBase
    return create_model("AgentplaneToolArgs", __base__=base, **fields)


def _annotations(spec: ActionSpec, mcp: McpBinding | None) -> ToolAnnotations | None:
    read_only = mcp.read_only_hint if mcp is not None else None
    if read_only is None:
        read_only = spec.effect == "read"
    open_world = mcp.open_world_hint if mcp is not None else None
    if open_world is None:
        open_world = spec.effect == "external"
    idempotent = mcp.idempotent_hint if mcp is not None else None
    if idempotent is None:
        idempotent = spec.is_idempotent
    return ToolAnnotations(
        title=mcp.title if mcp is not None else None,
        read_only_hint=read_only,
        destructive_hint=mcp.destructive_hint if mcp is not None else None,
        idempotent_hint=idempotent,
        open_world_hint=open_world,
    )


def _tool_fn(application: AsyncApplication, spec: ActionSpec, mcp: McpBinding) -> Any:
    async def tool_fn(*, mcp_context: Any = None, **kwargs: Any) -> Any:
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
        if mcp_context is not None:
            ctx.transport["elicitation"] = _SdkElicitation(mcp_context)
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
