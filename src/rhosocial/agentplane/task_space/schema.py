# src/rhosocial/agentplane/task_space/schema.py

"""Pydantic-compiled validation for task parameter and output schemas.

A task type declares JSON Schema rather than a Python class so the definition
stays serialisable. This module turns the supported schema subset into a
Pydantic model with ``create_model`` and validates callers' data through it:
``type``, ``properties``, ``required``, ``additionalProperties``, ``items``,
``enum``, ``minLength``, ``maxLength``, ``minimum`` and ``maximum``.
"""

from __future__ import annotations

import functools
import operator
import types
from collections.abc import Mapping
from typing import Annotated, Any, Literal
from uuid import uuid4

import pydantic
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StringConstraints,
    TypeAdapter,
    create_model,
    model_validator,
)

from ..errors import ValidationError

_UNSET = object()


class TaskPayloadSchema:
    """A Pydantic model compiled from one JSON Schema object."""

    def __init__(
        self,
        schema: Mapping[str, Any],
        *,
        closed_object: bool = False,
        where: str = "task schema",
    ) -> None:
        if not isinstance(schema, Mapping):
            raise ValidationError(f"{where} must be a JSON object")
        self._schema: dict[str, Any] = dict(schema)
        self._where = where
        if closed_object:
            self._require_closed_object(self._schema, where)
        self._model = self._object_model(self._schema, name="TaskPayload")
        self._adapter = TypeAdapter(self._model)

    def validate(self, value: Any, *, where: str) -> dict[str, Any]:
        """Validate *value* and return a JSON-native dict without absent fields."""
        try:
            parsed = self._adapter.validate_python(value)
        except pydantic.ValidationError as exc:
            problems = tuple(
                f"{self._location(error['loc'])}: {error['msg']}" for error in exc.errors()
            )
            raise ValidationError(
                f"{where} does not match the schema",
                details={"problems": list(problems)},
            ) from exc
        if not isinstance(parsed, BaseModel):
            raise ValidationError(f"{where} must be a JSON object")
        return parsed.model_dump(exclude_unset=True)

    @staticmethod
    def _location(loc: tuple[Any, ...]) -> str:
        if not loc:
            return "$"
        return ".".join(str(part) for part in loc)

    @staticmethod
    def _require_closed_object(schema: Mapping[str, Any], where: str) -> None:
        if schema.get("type") != "object":
            raise ValidationError(f"{where} must declare type 'object'")
        if schema.get("additionalProperties") is not False:
            raise ValidationError(f"{where} must set additionalProperties to false")
        if not isinstance(schema.get("properties"), Mapping):
            raise ValidationError(f"{where} must declare properties")

    @classmethod
    def _object_model(cls, schema: Mapping[str, Any], *, name: str) -> type[BaseModel]:
        if not isinstance(schema, Mapping):
            raise ValidationError("task schema object must be a JSON object")
        properties = schema.get("properties", {})
        if not isinstance(properties, Mapping):
            raise ValidationError("task schema properties must be a JSON object")
        required = schema.get("required", ())
        if isinstance(required, (str, bytes)) or not isinstance(required, (list, tuple)):
            raise ValidationError("task schema required must be an array of names")
        required_names = {item for item in required if isinstance(item, str)}
        if len(required_names) != len(required):
            raise ValidationError("task schema required must contain only strings")
        undeclared = sorted(required_names - set(properties))
        if undeclared:
            raise ValidationError(f"task schema requires undeclared properties: {undeclared}")
        fields: dict[str, Any] = {}
        for prop_name, prop_schema in properties.items():
            if not isinstance(prop_name, str) or not prop_name:
                raise ValidationError("task schema property names must be non-empty strings")
            if not isinstance(prop_schema, Mapping):
                raise ValidationError(f"task schema property {prop_name!r} must be a schema object")
            prop_type = cls._type_for(prop_schema, name=f"{name}__{prop_name}")
            if prop_name in required_names:
                fields[prop_name] = (prop_type, ...)
            else:
                fields[prop_name] = (prop_type, _UNSET)
        additional = schema.get("additionalProperties", True)
        extra: Literal["forbid", "allow"] = "forbid" if additional is False else "allow"
        model_name = f"{name}_{uuid4().hex[:8]}"
        validators: dict[str, Any] = {}
        if isinstance(additional, Mapping):
            extra_adapter = TypeAdapter(cls._type_for(additional, name=f"{name}__extra"))

            def check_additional(model: BaseModel) -> BaseModel:
                for key, value in (model.model_extra or {}).items():
                    try:
                        extra_adapter.validate_python(value)
                    except pydantic.ValidationError as exc:
                        first = exc.errors()[0]
                        raise ValueError(f"additional property {key!r}: {first['msg']}") from exc
                return model

            validators["check_additional_properties"] = model_validator(mode="after")(
                check_additional
            )
        return create_model(
            model_name,
            __config__=ConfigDict(extra=extra, validate_default=False),
            __validators__=validators,
            **fields,
        )

    @classmethod
    def _type_for(cls, schema: Mapping[str, Any], *, name: str) -> Any:
        if not isinstance(schema, Mapping):
            raise ValidationError("task schema subschema must be a JSON object")
        if "enum" in schema:
            values = schema["enum"]
            if not isinstance(values, (list, tuple)) or not values:
                raise ValidationError("task schema enum must be a non-empty array")
            try:
                return Literal[tuple(values)]
            except TypeError as exc:
                raise ValidationError("task schema enum values must be hashable") from exc
        raw_type = schema.get("type")
        if raw_type is None:
            if isinstance(schema.get("properties"), Mapping):
                return cls._object_model(schema, name=name)
            if "items" in schema:
                return cls._array_type(schema, name=name)
            return Any
        if isinstance(raw_type, str):
            names = [raw_type]
        elif isinstance(raw_type, (list, tuple)) and raw_type:
            names = list(raw_type)
        else:
            raise ValidationError("task schema type must be a name or a non-empty array")
        options = [cls._single_type(item, schema, name=f"{name}__{item}") for item in names]
        if any(option is Any for option in options):
            return Any
        if len(options) == 1:
            return options[0]
        return functools.reduce(operator.or_, options)

    @classmethod
    def _array_type(cls, schema: Mapping[str, Any], *, name: str) -> Any:
        items = schema.get("items")
        if items is None:
            return list[Any]
        if not isinstance(items, Mapping):
            raise ValidationError("task schema array items must be a schema object")
        item_type = cls._type_for(items, name=f"{name}__item")
        return types.GenericAlias(list, item_type)

    @classmethod
    def _single_type(cls, type_name: str, schema: Mapping[str, Any], *, name: str) -> Any:
        if type_name == "string":
            return cls._string_type(schema)
        if type_name == "integer":
            return cls._bounded(StrictInt, schema)
        if type_name == "number":
            return functools.reduce(
                operator.or_,
                (cls._bounded(StrictInt, schema), cls._bounded(StrictFloat, schema)),
            )
        if type_name == "boolean":
            return StrictBool
        if type_name == "null":
            return type(None)
        if type_name == "array":
            return cls._array_type(schema, name=name)
        if type_name == "object":
            return cls._object_model(schema, name=name)
        raise ValidationError(f"task schema type {type_name!r} is not supported")

    @staticmethod
    def _string_type(schema: Mapping[str, Any]) -> Any:
        constraints: dict[str, Any] = {}
        for key, target in (("minLength", "min_length"), ("maxLength", "max_length")):
            if key not in schema:
                continue
            value = schema[key]
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise ValidationError(f"task schema {key} must be a non-negative integer")
            constraints[target] = value
        if not constraints:
            return str
        return Annotated[str, StringConstraints(**constraints)]

    @staticmethod
    def _bounded(base: Any, schema: Mapping[str, Any]) -> Any:
        constraints: dict[str, Any] = {}
        for key, target in (("minimum", "ge"), ("maximum", "le")):
            if key not in schema:
                continue
            value = schema[key]
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValidationError(f"task schema {key} must be a number")
            constraints[target] = value
        if not constraints:
            return base
        return Annotated[base, Field(**constraints)]
