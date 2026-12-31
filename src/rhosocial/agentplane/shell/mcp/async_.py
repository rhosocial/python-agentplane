# src/rhosocial/agentplane/shell/mcp/async_.py

"""MCP shell over the official ``mcp`` SDK v2 ``MCPServer``.

The shell publishes one tool per ``ActionSpec`` from ``spec.mcp``. The tool's
input schema is the protocol-neutral ``protocol_schema()``; the dynamic Pydantic
arg model exists only for the SDK's validation, so its field types are that
schema's own shapes (``$ref``, unions, arrays, enums, objects) resolved through
``inputs.SchemaProjection`` — a value the published schema advertises is a value
the model accepts. Credentials arrive from the MCP transport's auth context,
never from tool arguments.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from typing import Any

import pydantic
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError, UnexpectedToolError
from mcp.server.mcpserver.tools.base import Tool
from mcp.server.mcpserver.tools.tool_manager import ToolManager
from mcp.server.mcpserver.utilities.func_metadata import ArgModelBase, FuncMetadata
from mcp.shared.exceptions import MCPError, NoBackChannelError
from mcp_types import CONNECTION_CLOSED, ToolAnnotations
from pydantic import ConfigDict, Field, create_model

from ...actions import ActionSpec, McpBinding
from ...application.async_ import AsyncApplication
from ...context import ActionContext
from ...errors import (
    AgentplaneError,
    ConfigurationError,
    ElicitationInvalidResponse,
    ElicitationUnavailable,
    ErrorFamily,
    Refusal,
    ValidationError,
)
from ...inputs import SchemaProjection, SchemaProjectionError, parse_input
from ...security.base import Principal
from ...security.delegated.base import ELICITATION_ACTIONS
from ...views import render_view
from .refusals import McpRefusal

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
    """Register every MCP-bound ActionSpec as a tool and/or a resource."""
    if not hasattr(server, "_tool_manager"):
        raise TypeError("MCP shell requires an mcp.server.mcpserver.MCPServer")

    manager = server._tool_manager
    if not isinstance(manager, _RefusingToolManager):
        # The SDK answers two refusals itself, its dispatcher turns both into
        # text-only results, and neither is reachable from a tool body. Substituting
        # the manager (rather than wrapping the server) keeps the SDK's own API
        # intact: `MCPServer.call_tool` delegates to it, so a programmatic caller
        # reads the same payload a client does.
        server._tool_manager = _RefusingToolManager(
            tools=manager.list_tools(),
            warn_on_duplicate_tools=server.settings.warn_on_duplicate_tools,
        )

    seen_tools: set[str] = set()
    seen_resources: set[str] = set()
    for mounted in application.actions:
        spec = mounted.spec
        if "mcp" not in spec.surfaces:
            continue
        if spec.mcp is not None:
            if spec.mcp.tool in seen_tools:
                raise ValidationError(
                    f"duplicate MCP tool {spec.mcp.tool!r}",
                    details={"tool": spec.mcp.tool},
                )
            seen_tools.add(spec.mcp.tool)
            tool = _build_tool(application, spec)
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
            raise McpRefusal.resource_error(exc, binding.uri) from exc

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
    schema = _tool_schema(spec, mcp)
    args_model = _args_model(schema, tool=mcp.tool)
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


def _args_model(schema: dict[str, Any], *, tool: str = "") -> type[ArgModelBase]:
    """The SDK's argument model: one field per published property.

    The field type is the projection of the property's own subschema, never a
    guess: a ``$ref`` into ``$defs``, an ``anyOf``/``oneOf`` union, an array of
    objects, an enum or an ``additionalProperties`` object all project onto the
    values the published schema advertises, so a conforming client's argument
    reaches the tool body. Objects project onto ``dict[str, Any]`` — the action's
    own ``Input`` model does the real validation, so this model must accept
    whatever it accepts and coerce nothing (a string for an object arm stays
    invalid).

    A property whose schema cannot be expressed stops the tool at mount time:
    publishing a parameter no conforming value fits is worse than refusing to
    publish it.
    """
    projection = SchemaProjection(schema)
    subject = f"MCP tool {tool!r}" if tool else "the MCP argument model"
    required = set(schema.get("required", []))
    fields: dict[str, Any] = {}
    for name, raw in (schema.get("properties") or {}).items():
        prop: Mapping[str, Any] = raw if isinstance(raw, Mapping) else {}
        try:
            annotation: Any = projection.annotation(raw, path=str(name))
        except SchemaProjectionError as exc:
            raise ConfigurationError(
                f"{subject} cannot express the published schema of {name!r}: "
                f"{exc.reason} (at {exc.path})",
                details={"tool": tool, "field": str(name), "subschema": exc.subschema},
            ) from exc
        default: Any = ... if name in required else prop.get("default")
        fields[name] = (annotation, Field(default, description=prop.get("description")))
    base = _OpenArgs if schema.get("additionalProperties") else ArgModelBase
    return create_model("AgentplaneToolArgs", __base__=base, **fields)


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
    async def tool_fn(*, mcp_context: Any = None, **kwargs: Any) -> Any:
        token = get_access_token()
        identity = _principal_from_token(token)
        credential = token.token if token is not None else None
        try:
            input_value = parse_input(spec.input, kwargs) if spec.input is not None else kwargs
        except AgentplaneError as exc:
            # Returned, not raised: a `ToolError` reaches the client as a text
            # block and nothing else, so the code, family and declared details
            # of the refusal would be lost on the way out.
            return McpRefusal.tool_result(exc)

        ctx = ActionContext(input=input_value, credential=credential, identity=identity)
        ctx.transport["name"] = "mcp"
        ctx.transport["mcp"] = {"tool": mcp.tool}
        ctx.transport["client_key"] = identity.subject if identity is not None else "mcp"
        if mcp_context is not None:
            ctx.transport["elicitation"] = _SdkElicitation(mcp_context)
        try:
            result = await application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            return McpRefusal.tool_result(exc)
        return _payload(result)

    tool_fn.__name__ = _TOOL_NAME
    return tool_fn


class _RefusingToolManager(ToolManager):
    """The SDK's own refusals, answered in this framework's shape.

    Two refusals never reach a tool body: a name the server never registered
    (raised before the tool is looked up) and arguments that do not match the
    published ``inputSchema`` (raised by the argument model before the function
    runs). The SDK's dispatcher catches both as ``ToolError`` and returns a
    text-only ``isError`` result — the one shape a client cannot decode — while
    every refusal the shell raises now carries code, family and details. Answering
    them here keeps the discipline unbroken on the paths the shell does not own.

    A crash stays a crash: ``UnexpectedToolError`` is re-raised so the SDK logs
    the traceback and withholds the text, exactly as before.
    """

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        context: Any,
        convert_result: bool = False,
    ) -> Any:
        try:
            return await super().call_tool(name, arguments, context, convert_result=convert_result)
        except UnexpectedToolError:
            raise
        except ToolError as exc:
            return self._refusal(name, exc)

    def _refusal(self, name: str, exc: ToolError) -> Any:
        """Classify the SDK's failure into a refusal this framework can emit."""
        cause = exc.__cause__
        if isinstance(cause, pydantic.ValidationError):
            return McpRefusal.invalid_arguments(name, self._rejected_fields(cause))
        if str(exc).startswith("Unknown tool"):
            return McpRefusal.unknown_tool(name)
        return McpRefusal.from_refusal(
            Refusal.of_text(
                "internal_error",
                ErrorFamily.INTERNAL,
                str(exc),
                details={"tool": name},
            )
        )

    @staticmethod
    def _rejected_fields(exc: pydantic.ValidationError) -> list[str]:
        """Field paths of a rejected argument set; the values are the caller's data."""
        return sorted({".".join(str(part) for part in row["loc"]) for row in exc.errors()})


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
