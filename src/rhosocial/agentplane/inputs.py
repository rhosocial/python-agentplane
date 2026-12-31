# src/rhosocial/agentplane/inputs.py

"""Protocol-neutral input contract.

Core defines only a typing.Protocol, so the framework stays dependency-free.
Validation is an application choice; the ``[pydantic]`` extra provides a default
implementation whose ``protocol_schema`` can feed REST/MCP/CLI/form generation.
:func:`mapping_input` is the stdlib alternative: a small field table becomes an
``InputModel`` with type coercion and a JSON schema.

:class:`SchemaProjection` is the other direction: it turns a published schema
back into the Python types a shell builds, so a protocol surface accepts exactly
the values the schema advertises.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal, Protocol, TypeVar, Union, cast, get_args, get_origin

InputT = TypeVar("InputT", bound="InputModel")

FieldType = Literal["string", "integer", "number", "boolean", "object", "array"]
_FIELD_TYPES = frozenset({"string", "integer", "number", "boolean", "object", "array"})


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

    def __post_init__(self) -> None:
        if not self.name.isidentifier():
            raise ValueError(f"field name {self.name!r} is not an identifier")
        if self.type not in _FIELD_TYPES:
            raise ValueError(f"field {self.name!r} has unknown type {self.type!r}")
        if self.required and self.default is not None:
            raise ValueError(f"required field {self.name!r} cannot have a default")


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


#: Keywords that narrow a value without changing which Python type accepts it.
#: A projection ignores them on purpose: the application's ``Input`` model is
#: where that narrowing is validated, and a shell that re-implemented it would
#: be stricter than the model it projects.
_NEUTRAL_KEYWORDS = frozenset(
    {
        "$anchor",
        "$comment",
        "$defs",
        "$id",
        "$schema",
        "contentEncoding",
        "contentMediaType",
        "default",
        "definitions",
        "dependentRequired",
        "deprecated",
        "description",
        "discriminator",
        "examples",
        "exclusiveMaximum",
        "exclusiveMinimum",
        "format",
        "maxContains",
        "maxItems",
        "maxLength",
        "maxProperties",
        "maximum",
        "minContains",
        "minItems",
        "minLength",
        "minProperties",
        "minimum",
        "multipleOf",
        "pattern",
        "propertyNames",
        "readOnly",
        "title",
        "unevaluatedItems",
        "unevaluatedProperties",
        "uniqueItems",
        "writeOnly",
    }
)

#: Keywords that describe an object, whatever else the subschema says.
_OBJECT_KEYWORDS = ("properties", "additionalProperties", "patternProperties", "required")

#: Keywords that describe an array.
_ARRAY_KEYWORDS = ("items", "prefixItems", "contains")

#: Keywords whose meaning is a set of values no Python annotation expresses.
#: A projection refuses them rather than approximating them with ``Any``: an
#: approximation would publish a parameter whose accepted values the client
#: cannot derive from the schema.
_REFUSED_KEYWORDS = frozenset({"dependentSchemas", "else", "if", "not", "then"})

#: The Python type each JSON type projects onto.
_KINDS_BY_TYPE: dict[type, str] = {
    str: "string",
    int: "integer",
    float: "number",
    bool: "boolean",
    list: "array",
    dict: "object",
    type(None): "null",
}

#: Every JSON object: the projection of an object arm. Nested constraints
#: (``properties``, ``required``, ``additionalProperties``) are the input
#: model's business, so a shell accepts any object and nothing else.
_OBJECT: Any = dict[str, Any]


class SchemaProjectionError(ValueError):
    """One published subschema this framework will not guess a Python type for.

    Raised where a shell builds its types from a schema. Refusing is the point:
    the alternative — a guessed type — publishes a parameter that no conforming
    client can pass. ``path`` locates the offender inside the property
    (``features.anyOf[0]``), ``subschema`` is the fragment itself.
    """

    def __init__(self, reason: str, *, path: str, subschema: Any) -> None:
        super().__init__(f"{reason} (at {path or '<root>'})")
        self.reason = reason
        self.path = path
        self.subschema = subschema


class SchemaProjection:
    """The Python types a published input schema asks a shell to build.

    A published ``inputSchema`` and the SDK-facing argument model must agree:
    the schema says what a client may send, so the model accepts exactly that
    shape — no less, because a published parameter that cannot be passed is the
    defect this class exists to prevent, and no more, because a shell that
    accepted a string for an object arm would smuggle past the input model.

    Resolution covers the shapes an ``InputModel`` can emit: ``$ref`` into the
    document's definitions, ``anyOf`` / ``oneOf`` unions, ``allOf`` intersections
    of object schemas, arrays (of objects included), enums and ``const``, and
    objects with ``additionalProperties``. An object arm projects onto
    :data:`_OBJECT` (``dict[str, Any]``) — any JSON object, nothing else — so a
    nested object reaches the input model intact and the model, not the shell,
    validates it.

    A construct it cannot express raises :class:`SchemaProjectionError` naming
    the path, so the shell refuses the tool at mount time instead of publishing
    a parameter no conforming value fits.
    """

    def __init__(self, document: Mapping[str, Any] | None = None) -> None:
        #: The whole schema, because ``$ref`` is only meaningful next to the
        #: ``$defs`` it points into; the property alone never carries them.
        self._document: dict[str, Any] = dict(document or {})

    def annotation(self, prop: Any, *, path: str = "") -> Any:
        """The Python type that accepts what *prop* accepts, and only that."""
        return self._annotation(prop, path, ())

    def kind(self, prop: Any, *, path: str = "") -> str:
        """One of the six JSON type names, plus ``null`` and ``any``."""
        return self._kind_of(self.annotation(prop, path=path))

    def _annotation(self, prop: Any, path: str, refs: tuple[str, ...]) -> Any:
        if prop is True:
            return Any
        if prop is False:
            raise SchemaProjectionError(
                "the subschema accepts no value", path=path, subschema=False
            )
        if not isinstance(prop, Mapping):
            raise SchemaProjectionError(
                f"a subschema must be a JSON object or a boolean, not {type(prop).__name__}",
                path=path,
                subschema=prop,
            )
        refused = _REFUSED_KEYWORDS.intersection(prop)
        if refused:
            raise SchemaProjectionError(
                f"the keyword(s) {sorted(refused)} describe a set of values no type expresses",
                path=path,
                subschema=dict(prop),
            )

        ref = prop.get("$ref")
        if isinstance(ref, str):
            target = self._dereference(ref, path, refs)
            siblings = {
                key: value
                for key, value in prop.items()
                if key != "$ref" and key not in _NEUTRAL_KEYWORDS
            }
            if siblings:
                # A ``$ref`` with annotation-relevant siblings is the
                # intersection of the two, exactly like ``allOf``.
                return self._annotation({"allOf": [target, siblings]}, path, refs + (ref,))
            return self._annotation(target, path, refs + (ref,))

        for keyword in ("anyOf", "oneOf"):
            arms = prop.get(keyword)
            if arms is None:
                continue
            if not isinstance(arms, list):
                raise SchemaProjectionError(
                    f"{keyword} must be an array of subschemas", path=path, subschema=dict(prop)
                )
            return self._union(
                [
                    self._annotation(arm, f"{path}.{keyword}[{index}]", refs)
                    for index, arm in enumerate(arms)
                ],
                path,
                dict(prop),
            )

        all_of = prop.get("allOf")
        if all_of is not None:
            if not isinstance(all_of, list):
                raise SchemaProjectionError(
                    "allOf must be an array of subschemas", path=path, subschema=dict(prop)
                )
            resolved = [
                self._annotation(arm, f"{path}.allOf[{index}]", refs)
                for index, arm in enumerate(all_of)
            ]
            for index, annotation in enumerate(resolved):
                # An arm that is only neutral keywords constrains nothing; every
                # other arm has to describe an object for the intersection to be
                # an object.
                if annotation is not Any and annotation != _OBJECT:
                    raise SchemaProjectionError(
                        "this allOf arm is not an object schema, so the intersection is not one",
                        path=f"{path}.allOf[{index}]",
                        subschema=all_of[index],
                    )
            return _OBJECT

        types = prop.get("type")
        if isinstance(types, str):
            return self._typed(types, prop, path, refs)
        if isinstance(types, list):
            if not types:
                raise SchemaProjectionError(
                    "an empty type list accepts no value", path=path, subschema=dict(prop)
                )
            return self._union(
                [self._typed(str(kind), prop, path, refs) for kind in types],
                path,
                dict(prop),
            )

        if "const" in prop or "enum" in prop:
            return self._literal(prop, path)
        if any(keyword in prop for keyword in _OBJECT_KEYWORDS):
            return _OBJECT
        if any(keyword in prop for keyword in _ARRAY_KEYWORDS):
            return self._items(prop, path, refs)
        # Nothing said about the shape: ``{}`` accepts any value, and so does
        # ``Any`` — the honest projection for a field the input model leaves
        # unconstrained.
        return Any

    def _dereference(self, ref: str, path: str, refs: tuple[str, ...]) -> Any:
        """The subschema *ref* points at, from the document's own definitions."""
        if ref in refs:
            raise SchemaProjectionError(
                f"the reference {ref!r} refers back to itself", path=path, subschema={"$ref": ref}
            )
        if not ref.startswith("#/"):
            raise SchemaProjectionError(
                f"the reference {ref!r} is not a local JSON pointer",
                path=path,
                subschema={"$ref": ref},
            )
        target: Any = self._document
        for token in ref[2:].split("/"):
            token = token.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, Mapping) or token not in target:
                reason = (
                    f"the reference {ref!r} names nothing in this document"
                    if self._document
                    else f"the reference {ref!r} cannot be resolved: no document was supplied, "
                    "so the definitions it points into are unknown"
                )
                raise SchemaProjectionError(reason, path=path, subschema={"$ref": ref})
            target = target[token]
        return target

    def _union(self, annotations: Sequence[Any], path: str, prop: Mapping[str, Any]) -> Any:
        """One annotation for a union of arms; ``Any`` swallows the rest."""
        if not annotations:
            raise SchemaProjectionError(
                "an empty union accepts no value", path=path, subschema=dict(prop)
            )
        unique: list[Any] = []
        for annotation in annotations:
            if annotation is Any:
                return Any
            if annotation not in unique:
                unique.append(annotation)
        if len(unique) == 1:
            return unique[0]
        merged: Any = unique[0]
        for annotation in unique[1:]:
            # The arms are runtime values, so PEP 604's ``X | Y`` syntax cannot
            # spell the union: ``Union[...]`` is the only form that takes a tuple
            # built at run time.
            merged = Union[merged, annotation]  # noqa: UP007
        return merged

    def _typed(self, kind: str, prop: Mapping[str, Any], path: str, refs: tuple[str, ...]) -> Any:
        """The annotation of one ``type`` value, narrowed by an enum if present."""
        base: Any
        if kind == "string":
            base = str
        elif kind == "integer":
            base = int
        elif kind == "number":
            base = float
        elif kind == "boolean":
            base = bool
        elif kind == "null":
            base = type(None)
        elif kind == "object":
            base = _OBJECT
        elif kind == "array":
            base = self._items(prop, path, refs)
        else:
            raise SchemaProjectionError(
                f"the JSON type {kind!r} names nothing this framework can express",
                path=path,
                subschema=dict(prop),
            )
        if "const" in prop or "enum" in prop:
            return self._literal(prop, path)
        return base

    def _items(self, prop: Mapping[str, Any], path: str, refs: tuple[str, ...]) -> Any:
        """``list[...]`` for the declared item shape; ``list[Any]`` when unstated."""
        items = prop.get("items")
        if isinstance(items, list):
            raise SchemaProjectionError(
                "a draft-04 tuple 'items' array cannot be expressed as one item type",
                path=path,
                subschema=dict(prop),
            )
        if items is None or items is True or items is False:
            return list[Any]
        if isinstance(items, Mapping) and not items:
            return list[Any]
        item_type: Any = self._annotation(items, f"{path}.items", refs)
        return list[item_type]

    def _literal(self, prop: Mapping[str, Any], path: str) -> Any:
        """``Literal[...]`` for the exact values an enum or ``const`` allows."""
        values: Any = [prop["const"]] if "const" in prop else prop.get("enum")
        if not isinstance(values, list):
            raise SchemaProjectionError(
                "enum must be an array of values", path=path, subschema=dict(prop)
            )
        if not values:
            raise SchemaProjectionError(
                "an empty enum accepts no value", path=path, subschema=dict(prop)
            )
        for value in values:
            if not isinstance(value, (str, int, float, bool, type(None))):
                raise SchemaProjectionError(
                    f"the enum value {value!r} is not a JSON scalar a Literal expresses",
                    path=path,
                    subschema=dict(prop),
                )
        literal: Any = cast(Any, Literal)[values[0]]
        for value in values[1:]:
            literal = Union[literal, cast(Any, Literal)[value]]  # noqa: UP007
        return literal

    @staticmethod
    def _kind_of(annotation: Any) -> str:
        if annotation is Any:
            return "any"
        origin = get_origin(annotation)
        if origin is Literal:
            return SchemaProjection._literal_kind(get_args(annotation))
        if origin is Union:
            arms = [arm for arm in get_args(annotation) if arm is not type(None)]
            if not arms:
                return "null"
            return SchemaProjection._kind_of(arms[0])
        base = origin or annotation
        known = _KINDS_BY_TYPE.get(base) if isinstance(base, type) else None
        return known or "any"

    @staticmethod
    def _literal_kind(values: Sequence[Any]) -> str:
        remaining = [value for value in values if value is not None]
        if not remaining:
            return "null"
        kinds = {_KINDS_BY_TYPE.get(type(value)) for value in remaining}
        if len(kinds) == 1:
            kind = kinds.pop()
            if kind is not None:
                return kind
        return "any"


def schema_type(prop: Mapping[str, Any], document: Mapping[str, Any] | None = None) -> str:
    """The JSON type of one schema property.

    Pydantic v2 spells ``int | None`` as ``{"anyOf": [{"type": "integer"},
    {"type": "null"}]}`` and a nested model as ``{"$ref": "#/$defs/Name"}``, so a
    shell that reads only ``prop["type"]`` sees nothing. Pass the whole
    *document* — the same ``protocol_schema()`` the property came from — and the
    reference resolves; without it a ``$ref`` cannot be followed.

    Returns one of the six JSON type names, ``null``, or ``any`` for a property
    that constrains nothing. Raises :class:`SchemaProjectionError` for a shape
    no type expresses, which is a mount-time problem, not a caller's.
    """
    return SchemaProjection(document).kind(prop)
