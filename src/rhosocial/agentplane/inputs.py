# src/rhosocial/agentplane/inputs.py

"""Protocol-neutral input contract.

Core defines only a typing.Protocol, so the framework stays dependency-free.
Validation is an application choice; the ``[pydantic]`` extra provides a default
implementation whose ``protocol_schema`` can feed REST/MCP/CLI/form generation.
:func:`mapping_input` is the stdlib alternative: a small field table becomes an
``InputModel`` with type coercion and a JSON schema.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar, cast

InputT = TypeVar("InputT", bound="InputModel")

FieldType = Literal["string", "integer", "number", "boolean", "object", "array"]
_FIELD_TYPES = frozenset({"string", "integer", "number", "boolean", "object", "array"})

#: Whether a field carries the caller's own identity or names an identity the
#: action administers (a target). Only the caller is forbidden as action input;
#: a target must say so explicitly through this role.
IdentityRole = Literal["caller", "target"]

#: JSON-Schema extension key that carries :data:`IdentityRole` into
#: ``protocol_schema()``. A custom ``InputModel`` marks a target field by
#: putting ``{"x-agentplane-identity-role": "target"}`` on the property;
#: Pydantic models do it with ``Field(json_schema_extra=...)``.
IDENTITY_ROLE_KEY = "x-agentplane-identity-role"
IDENTITY_ROLE_TARGET = "target"


class InputModel(Protocol):
    """Parse raw protocol data into a validated input, and expose its schema."""

    @classmethod
    def from_protocol_data(cls: type[InputT], raw: Mapping[str, Any]) -> InputT: ...

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]: ...


@dataclass(frozen=True)
class FieldSpec:
    """One field of a :func:`mapping_input` model."""

    name: str
    type: FieldType = "string"
    required: bool = False
    default: Any = None
    description: str = ""
    #: ``"caller"`` (default) or ``"target"``: a target names the identity the
    #: action administers and is the only legitimate reason for an identity
    #: field to appear in an action's input. See ``guard.assert_identity_not_action_input``.
    identity: IdentityRole = "caller"

    def __post_init__(self) -> None:
        if not self.name.isidentifier():
            raise ValueError(f"field name {self.name!r} is not an identifier")
        if self.type not in _FIELD_TYPES:
            raise ValueError(f"field {self.name!r} has unknown type {self.type!r}")
        if self.required and self.default is not None:
            raise ValueError(f"required field {self.name!r} cannot have a default")
        if self.identity not in {"caller", "target"}:
            raise ValueError(f"field {self.name!r} has unknown identity role {self.identity!r}")


def _coerce(spec: FieldSpec, value: Any) -> Any:
    if spec.type == "string":
        return str(value)
    if spec.type == "integer":
        if isinstance(value, bool):
            raise ValueError("bool is not an integer")
        return int(value)
    if spec.type == "number":
        if isinstance(value, bool):
            raise ValueError("bool is not a number")
        return float(value)
    if spec.type == "boolean":
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "yes", "on"}
        raise ValueError("not a boolean")
    if spec.type == "object":
        if not isinstance(value, Mapping):
            raise ValueError("not an object")
        return dict(value)
    if spec.type == "array":
        if not isinstance(value, (list, tuple)):
            raise ValueError("not an array")
        return list(value)
    raise ValueError(f"unknown type {spec.type!r}")


class _MappingInput:
    """Base of the generated models: a field table plus typed accessors."""

    _fields: tuple[FieldSpec, ...] = ()

    def __init__(self, **values: Any) -> None:
        for spec in self._fields:
            setattr(self, spec.name, values.get(spec.name, spec.default))

    def __repr__(self) -> str:
        shown = ", ".join(f"{spec.name}={getattr(self, spec.name)!r}" for spec in self._fields)
        return f"{type(self).__name__}({shown})"

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> _MappingInput:
        from .errors import ValidationError

        known = {spec.name for spec in cls._fields}
        unknown = set(raw) - known
        if unknown:
            raise ValidationError(
                f"unknown fields: {sorted(unknown)}",
                details={"fields": sorted(unknown)},
            )
        values: dict[str, Any] = {}
        for spec in cls._fields:
            value = raw.get(spec.name)
            if value is None:
                if spec.required:
                    raise ValidationError(
                        f"{spec.name} is required",
                        details={"field": spec.name},
                    )
                values[spec.name] = spec.default
                continue
            try:
                values[spec.name] = _coerce(spec, value)
            except (TypeError, ValueError) as exc:
                raise ValidationError(
                    f"{spec.name} must be a {spec.type}",
                    details={"field": spec.name, "type": spec.type},
                ) from exc
        return cls(**values)

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        properties: dict[str, Any] = {}
        required: list[str] = []
        for spec in cls._fields:
            prop: dict[str, Any] = {"type": spec.type}
            if spec.description:
                prop["description"] = spec.description
            if not spec.required and spec.default is not None:
                prop["default"] = spec.default
            if spec.identity == IDENTITY_ROLE_TARGET:
                prop[IDENTITY_ROLE_KEY] = IDENTITY_ROLE_TARGET
            properties[spec.name] = prop
            if spec.required:
                required.append(spec.name)
        schema: dict[str, Any] = {"type": "object", "properties": properties}
        if required:
            schema["required"] = required
        return schema


def mapping_input(class_name: str, fields: Sequence[FieldSpec]) -> type[InputModel]:
    """Build a stdlib ``InputModel`` from a field table.

    The generated class validates required fields, rejects unknown ones,
    coerces the six JSON scalar/container types and renders ``protocol_schema``
    for MCP/REST/CLI generation. It is deliberately strict but shallow: nested
    validation belongs to the ``[pydantic]`` extra or the application.
    """
    names = [spec.name for spec in fields]
    if len(set(names)) != len(names):
        raise ValueError(f"{class_name} declares duplicate fields")
    generated = type(
        class_name,
        (_MappingInput,),
        {"_fields": tuple(fields), "__slots__": tuple(names)},
    )
    return cast(type[InputModel], generated)


def parse_input(model: type[InputT] | None, raw: Mapping[str, Any] | None) -> InputT | None:
    """Parse when a model is declared, otherwise return ``None``."""
    if model is None or raw is None:
        return None
    return model.from_protocol_data(raw)


def schema_type(prop: Mapping[str, Any]) -> str:
    """The JSON type of one schema property.

    Pydantic v2 spells ``int | None`` as ``{"anyOf": [{"type": "integer"},
    {"type": "null"}]}``, so a shell that reads ``prop["type"]`` sees nothing
    and falls back to string. Resolve unions to their first non-null arm, and
    treat an unresolvable property as an opaque value.
    """
    kind = prop.get("type")
    if isinstance(kind, str):
        return kind
    for key in ("anyOf", "oneOf"):
        options = prop.get(key)
        if not isinstance(options, list):
            continue
        for option in options:
            if not isinstance(option, Mapping):
                continue
            resolved = schema_type(option)
            if resolved != "null":
                return resolved
    if prop.get("properties") or prop.get("additionalProperties"):
        return "object"
    if prop.get("items"):
        return "array"
    return "string"
