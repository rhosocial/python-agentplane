# tests/unit/test_mapping_input.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import FieldSpec, ValidationError, mapping_input

FindInput = mapping_input(
    "FindInput",
    (
        FieldSpec("repository", "string", required=True, description="owner/repo"),
        FieldSpec("limit", "integer", default=30),
        FieldSpec("ratio", "number"),
        FieldSpec("include_jobs", "boolean", default=False),
        FieldSpec("filters", "object"),
        FieldSpec("tags", "array"),
    ),
)


def test_schema_is_generated_from_the_table() -> None:
    schema = FindInput.protocol_schema()
    assert schema["required"] == ["repository"]
    assert schema["properties"]["repository"] == {
        "type": "string",
        "description": "owner/repo",
    }
    assert schema["properties"]["limit"]["default"] == 30
    assert "default" not in schema["properties"]["ratio"]


def test_required_and_unknown_fields_are_rejected() -> None:
    with pytest.raises(ValidationError):
        FindInput.from_protocol_data({})
    with pytest.raises(ValidationError):
        FindInput.from_protocol_data({"repository": "a/b", "nope": 1})


def test_values_are_coerced_and_defaults_applied() -> None:
    value = FindInput.from_protocol_data(
        {
            "repository": "a/b",
            "limit": "5",
            "ratio": 2,
            "include_jobs": "true",
            "filters": {"branch": "main"},
            "tags": ["x"],
        }
    )
    assert value.repository == "a/b"
    assert value.limit == 5
    assert value.ratio == 2.0
    assert value.include_jobs is True
    assert value.filters == {"branch": "main"}
    assert value.tags == ["x"]

    defaults = FindInput.from_protocol_data({"repository": "a/b"})
    assert defaults.limit == 30
    assert defaults.include_jobs is False
    assert defaults.ratio is None


@pytest.mark.parametrize(
    "raw",
    [
        {"repository": "a/b", "limit": "many"},
        {"repository": "a/b", "include_jobs": 3},
        {"repository": "a/b", "filters": ["not", "an", "object"]},
        {"repository": "a/b", "tags": "not-an-array"},
    ],
)
def test_bad_values_are_rejected(raw: dict) -> None:
    with pytest.raises(ValidationError):
        FindInput.from_protocol_data(raw)


def test_duplicate_fields_are_rejected() -> None:
    with pytest.raises(ValueError):
        mapping_input("Dup", (FieldSpec("x"), FieldSpec("x")))


def test_a_required_field_cannot_have_a_default() -> None:
    with pytest.raises(ValueError):
        FieldSpec("x", required=True, default=1)


def test_schema_type_resolves_optional_and_container_properties() -> None:
    from rhosocial.agentplane import schema_type

    assert schema_type({"type": "string"}) == "string"
    assert schema_type({"anyOf": [{"type": "integer"}, {"type": "null"}]}) == "integer"
    assert schema_type({"anyOf": [{"type": "null"}, {"type": "array", "items": {}}]}) == "array"
    assert schema_type({"properties": {"a": {"type": "string"}}}) == "object"
    assert schema_type({"additionalProperties": {"type": "string"}}) == "object"
    assert schema_type({}) == "string"


def test_pydantic_input_is_the_recommended_model() -> None:
    pydantic = pytest.importorskip("pydantic")
    from rhosocial.agentplane.extras.pydantic import PydanticInput

    class FindInput(PydanticInput):
        repository: str = pydantic.Field(description="owner/repo")
        limit: int = 10

    value = FindInput.from_protocol_data({"repository": "a/b", "limit": "5"})
    assert value.repository == "a/b"
    assert value.limit == 5

    with pytest.raises(pydantic.ValidationError):
        FindInput.from_protocol_data({"repository": "a/b", "nope": 1})

    schema = FindInput.protocol_schema()
    assert schema["required"] == ["repository"]
    assert schema["properties"]["limit"]["default"] == 10
