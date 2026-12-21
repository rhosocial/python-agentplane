# src/rhosocial/agentplane/surfaces/projection.py

"""One ``ActionSpec`` projected into each protocol's schema language.

MCP tool schemas and REST OpenAPI operations are two renderings of the same
declaration, so they are generated here from ``spec.input`` / ``spec.output``
rather than re-described by each shell.  A shell only decides where the
projection is placed (a tool's ``parameters``, a route's ``openapi_extra``).

The one deliberate asymmetry is the MCP channel: fields a binding marks as
``sensitive_fields`` are removed from the MCP tool schema, because the MCP
channel must not carry credentials or secret-grade data.  REST keeps them --
it is the channel that may carry such values.
"""

from __future__ import annotations

from typing import Any

from ..actions import ActionSpec, McpBinding
from ..errors import ValidationError

#: Schema for an action that declares no input: an empty JSON object.
EMPTY_INPUT_SCHEMA: dict[str, Any] = {"type": "object", "properties": {}}

#: The error envelope every shell emits for a semantic error.
ERROR_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["error"],
    "properties": {
        "error": {
            "type": "object",
            "required": ["code", "message", "details"],
            "properties": {
                "code": {"type": "string"},
                "message": {"type": "string"},
                "details": {"type": "object"},
                "retry_after": {"type": "number"},
            },
        }
    },
}


def input_schema(spec: ActionSpec) -> dict[str, Any]:
    """The action's input as JSON Schema, shared by every surface."""
    if spec.input is None:
        return dict(EMPTY_INPUT_SCHEMA)
    return dict(spec.input.protocol_schema())


def output_schema(spec: ActionSpec) -> dict[str, Any]:
    """The action's declared output as JSON Schema.

    An output type that does not implement ``protocol_schema()`` is left
    undescribed (``{}`` = any JSON value): the framework does not guess a shape
    from a Python type, and V is plain data that a shell renders.
    """
    if spec.output is None:
        return {}
    schema = getattr(spec.output, "protocol_schema", None)
    if callable(schema):
        return dict(schema())
    return {}


def mcp_tool_schema(spec: ActionSpec, binding: McpBinding | None = None) -> dict[str, Any]:
    """The MCP tool's ``inputSchema``: the shared input minus sensitive fields."""
    schema = input_schema(spec)
    if binding is None or not binding.sensitive_fields:
        return schema
    sensitive = set(binding.sensitive_fields)
    properties = dict(schema.get("properties", {}))
    required = [name for name in schema.get("required", []) if name not in sensitive]
    for name in sensitive:
        if name in schema.get("required", []):
            raise ValidationError(
                f"MCP tool {binding.tool!r} requires sensitive field {name!r}; "
                "use REST/Web for that channel",
                details={"tool": binding.tool, "field": name},
            )
        properties.pop(name, None)
    schema["properties"] = properties
    if required:
        schema["required"] = required
    else:
        schema.pop("required", None)
    return schema


def rest_openapi_extra(spec: ActionSpec, *, unsupported: bool = False) -> dict[str, Any]:
    """The OpenAPI operation fields FastAPI cannot infer from the endpoint.

    The endpoint takes a ``Request`` and returns a ``Response``, so FastAPI
    knows neither the body nor the answer.  Both come from the spec here:
    ``requestBody`` is :func:`input_schema`, the success response documents
    :func:`output_schema`, and ``x-agentplane-action`` names the action so a
    generated document can be matched against the MCP tools.
    """
    status = spec.rest.status if spec.rest is not None else 200
    if unsupported:
        responses: dict[Any, Any] = {
            501: {
                "description": "This surface does not carry the action",
                "content": {"application/json": {"schema": ERROR_SCHEMA}},
            }
        }
    elif status == 204:
        responses = {204: {"description": "No content"}}
    else:
        responses = {
            status: {
                "description": spec.summary or spec.id,
                "content": {"application/json": {"schema": output_schema(spec)}},
            }
        }
    return {
        "requestBody": {
            "required": True,
            "content": {"application/json": {"schema": input_schema(spec)}},
        },
        "responses": responses,
        "x-agentplane-action": spec.id,
    }
