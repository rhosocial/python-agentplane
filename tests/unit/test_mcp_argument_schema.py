# tests/unit/test_mcp_argument_schema.py
"""The MCP argument model follows the published ``inputSchema``.

An ``Input`` model publishes one JSON Schema and the SDK validates arguments
against a second, dynamically built Pydantic model. If the two disagree, a
parameter exists on the wire that no conforming client can pass: an object arm
(``{"$ref": "#/$defs/QueryDraft"}``) typed ``str`` refuses the object the schema
advertises and accepts a string the input model then refuses, so the field is
unusable in both directions.

These tests pin both halves: the shapes now resolve (a nested object reaches the
action as a validated model), the published schema and the argument model accept
the same values, and a subschema no type expresses stops the tool at mount time
instead of being guessed.
"""

from __future__ import annotations

import json
from typing import Any, Literal

import pytest

pytest.importorskip("pydantic")

from mcp.server.mcpserver import MCPServer  # noqa: E402
from pydantic import Field  # noqa: E402

from rhosocial.agentplane import (  # noqa: E402
    ActionSpec,
    AsyncApplication,
    AsyncMountedAction,
    ConfigurationError,
    McpBinding,
    SchemaProjection,
)
from rhosocial.agentplane.action.async_ import AsyncAction  # noqa: E402
from rhosocial.agentplane.core.container.async_ import AsyncContainer  # noqa: E402
from rhosocial.agentplane.extras.pydantic import PydanticInput  # noqa: E402
from rhosocial.agentplane.shell.mcp.async_ import _args_model, _tool_schema  # noqa: E402
from rhosocial.agentplane.surfaces.async_ import abare_surface  # noqa: E402

FEATURES = {"entity": "sales_tax_allocation", "limit": 10}


class QueryDraft(PydanticInput):
    """A nested object, the way a downstream app declares one."""

    entity: str
    limit: int = 10


class DryRunInput(PydanticInput):
    source: str
    features: QueryDraft | None = None
    catalog_version: str = Field(default="taco-2027-01-01")


class _DryRun(AsyncAction):
    """Reports what it received, so the test can tell a model from a mapping."""

    async def run(self, ctx: Any) -> Any:
        features = ctx.input.features
        return {
            "received": None if features is None else type(features).__name__,
            "entity": None if features is None else features.entity,
            "limit": None if features is None else features.limit,
        }


class _DanglingRefInput:
    """An input model whose published schema points at no definition."""

    @classmethod
    def from_protocol_data(cls, raw: Any) -> Any:
        return cls()

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"cursor": {"$ref": "#/$defs/Nowhere"}},
            "required": ["cursor"],
        }


class _NegatedInput:
    """An input model publishing a shape no Python type expresses."""

    @classmethod
    def from_protocol_data(cls, raw: Any) -> Any:
        return cls()

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {"cursor": {"not": {"type": "object"}}},
        }


def _spec(action: AsyncAction, input_model: Any, tool: str) -> ActionSpec:
    return ActionSpec(
        id=tool,
        action=action,
        track="async",
        input=input_model,
        credential="none",
        surfaces=frozenset({"mcp"}),
        mcp=McpBinding(tool=tool, read_only_hint=True),
    )


def _server(spec: ActionSpec) -> MCPServer:
    application = AsyncApplication(
        title="test",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="mcp"),),
        surfaces={"mcp": abare_surface("mcp")},
    )
    server = MCPServer("test")
    application.mount_mcp(server)  # type: ignore[arg-type]
    return server


def _published(spec: ActionSpec) -> dict[str, Any]:
    assert spec.mcp is not None
    return _tool_schema(spec, spec.mcp)


async def test_a_nested_object_round_trips_through_call_tool() -> None:
    """The published arm, sent as the published shape, reaches the action.

    Not a string carrying JSON: the object goes through the SDK's argument model
    and then the action's own ``DryRunInput``, and the action receives a
    ``QueryDraft`` instance.
    """
    server = _server(_spec(_DryRun(), DryRunInput, "nlq_dry_run"))

    result = await server.call_tool(
        "nlq_dry_run",
        {"source": "warehouse_exts", "features": FEATURES},
    )

    assert result.is_error is False
    payload = json.loads(result.content[0].text)  # type: ignore[union-attr]
    assert payload == {
        "received": "QueryDraft",
        "entity": "sales_tax_allocation",
        "limit": 10,
    }


async def test_a_json_string_for_an_object_arm_is_not_smuggled() -> None:
    """No coercion at this layer: the projection refuses a string for an object.

    (The SDK's own ``pre_parse_json`` may parse a JSON string before validation —
    an accommodation for desktop clients, not this framework's rule. What is
    pinned here is that the argument model itself never coerces.)
    """
    spec = _spec(_DryRun(), DryRunInput, "nlq_dry_run")
    args_model = _args_model(_published(spec), tool="nlq_dry_run")

    with pytest.raises(ValueError):
        args_model.model_validate({"source": "s", "features": json.dumps(FEATURES)})


def test_the_published_schema_and_the_argument_model_agree() -> None:
    """Same field, same shape: each published property accepts what it advertises.

    One case per supported construct — ``$ref``, an ``anyOf`` of object and null,
    an array of objects, an enum and an ``additionalProperties`` object — with a
    conforming value the published schema allows and one it does not.
    """

    class RefInput(PydanticInput):
        features: QueryDraft | None = None

    class ScalarOrObjectInput(PydanticInput):
        target: str | QueryDraft

    class ArrayOfObjectsInput(PydanticInput):
        drafts: list[QueryDraft]

    class EnumInput(PydanticInput):
        mode: Literal["fast", "slow"]

    class AdditionalPropertiesInput(PydanticInput):
        metadata: dict[str, int]

    cases: list[tuple[str, Any, str, str, dict[str, Any], dict[str, Any]]] = [
        (
            "ref",
            RefInput,
            "features",
            "object",
            {"features": FEATURES},
            {"features": "a string"},
        ),
        (
            "anyOf",
            ScalarOrObjectInput,
            "target",
            "string",
            {"target": "sales_tax_allocation"},
            {"target": 7},
        ),
        (
            "anyOf-object-arm",
            ScalarOrObjectInput,
            "target",
            "string",
            {"target": FEATURES},
            {"target": [FEATURES]},
        ),
        (
            "array-of-objects",
            ArrayOfObjectsInput,
            "drafts",
            "array",
            {"drafts": [FEATURES]},
            {"drafts": FEATURES},
        ),
        (
            "enum",
            EnumInput,
            "mode",
            "string",
            {"mode": "fast"},
            {"mode": "medium"},
        ),
        (
            "additional-properties",
            AdditionalPropertiesInput,
            "metadata",
            "object",
            {"metadata": {"rows": 3}},
            {"metadata": [3]},
        ),
    ]

    for name, model, field, kind, accepted, refused in cases:
        spec = _spec(_DryRun(), model, f"probe_{name.replace('-', '_')}")
        schema = _published(spec)
        prop = schema["properties"][field]
        args_model = _args_model(schema, tool=spec.id)

        assert SchemaProjection(schema).kind(prop, path=field) == kind, name
        assert args_model.model_validate(accepted) is not None, name
        with pytest.raises(ValueError):
            args_model.model_validate(refused)


def test_a_published_ref_is_read_out_of_the_document_definitions() -> None:
    """The projection resolves the arm the property alone cannot.

    ``{"anyOf": [{"$ref": "#/$defs/QueryDraft"}, {"type": "null"}]}`` carries no
    ``type`` of its own; the definition does, and the annotation must not fall
    back to a scalar.
    """
    spec = _spec(_DryRun(), DryRunInput, "nlq_dry_run")
    schema = _published(spec)
    projection = SchemaProjection(schema)

    annotation = projection.annotation(schema["properties"]["features"], path="features")

    assert annotation is not str, "a $ref must resolve to the definition's type"
    assert type(None) in getattr(annotation, "__args__", ())


def test_an_all_of_intersection_of_object_schemas_projects_onto_an_object() -> None:
    """``allOf`` over object schemas is an object; anything else is refused."""
    document: dict[str, Any] = {
        "type": "object",
        "$defs": {"Draft": {"type": "object", "properties": {"entity": {"type": "string"}}}},
        "properties": {
            "features": {"allOf": [{"$ref": "#/$defs/Draft"}, {"required": ["entity"]}]},
        },
        "required": ["features"],
    }
    args_model = _args_model(document, tool="intersected")

    assert args_model.model_validate({"features": {"entity": "sales_tax_allocation"}})
    with pytest.raises(ValueError):
        args_model.model_validate({"features": "sales_tax_allocation"})


def test_a_mixed_all_of_stops_the_tool_at_mount() -> None:
    with pytest.raises(ConfigurationError) as raised:
        _args_model(
            {
                "type": "object",
                "properties": {"cursor": {"allOf": [{"type": "string"}, {"maxLength": 5}]}},
            },
            tool="mixed",
        )

    assert "mixed" in str(raised.value)
    assert "allOf" in str(raised.value)


def test_an_unresolvable_ref_stops_the_tool_at_mount() -> None:
    """A dangling ``$ref`` is a declaration defect, refused where it is declared."""
    with pytest.raises(ConfigurationError) as raised:
        _server(_spec(_DryRun(), _DanglingRefInput, "dangling_cursor"))

    message = str(raised.value)
    assert "dangling_cursor" in message, "the refusal names the tool"
    assert "cursor" in message, "the refusal names the property"
    assert "#/$defs/Nowhere" in message, "the refusal names the offending subschema"
    assert raised.value.details["field"] == "cursor"


def test_a_negated_schema_stops_the_tool_at_mount() -> None:
    """A construct no type expresses is refused, never approximated by ``Any``."""
    with pytest.raises(ConfigurationError) as raised:
        _server(_spec(_DryRun(), _NegatedInput, "negated_cursor"))

    message = str(raised.value)
    assert "negated_cursor" in message
    assert "not" in message
