# src/rhosocial/agentplane/assist/serialization.py

"""The JSON boundary shared by every assist contract.

Contracts are stdlib dataclasses. ``to_json`` emits JSON-native values only;
``from_json`` validates instead of trusting: unknown fields, missing fields and
a mismatched ``schema_version`` are errors rather than silent drops. That is
what lets an application store the JSON in a JSONB column and migrate it later.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from enum import Enum
from typing import Any
from uuid import UUID

#: Bumped when the wire shape of a contract changes in a non-additive way.
SCHEMA_VERSION = 1


class JsonShape:
    """Static rules for the JSON form of a contract object.

    One object rather than a set of free functions: every rule here belongs to
    the same boundary (JSON in, JSON out), and each contract calls them from its
    own ``to_json`` / ``from_json``.
    """

    @staticmethod
    def object(value: object, *, where: str) -> dict[str, Any]:
        """Require a JSON object and return a plain ``dict`` copy."""
        if not isinstance(value, Mapping):
            raise TypeError(f"{where} must be a JSON object, got {type(value).__name__}")
        data: dict[str, Any] = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise TypeError(f"{where} keys must be strings, got {key!r}")
            data[key] = item
        return data

    @staticmethod
    def fields(
        value: object,
        required: frozenset[str] | set[str] | tuple[str, ...],
        optional: frozenset[str] | set[str] | tuple[str, ...] = (),
        *,
        where: str,
    ) -> dict[str, Any]:
        """Reject missing and unknown fields, returning the exact field set."""
        data = JsonShape.object(value, where=where)
        required_names = frozenset(required)
        optional_names = frozenset(optional)
        present = set(data)
        missing = required_names - present
        if missing:
            raise ValueError(f"{where} is missing fields: {sorted(missing)}")
        unknown = present - required_names - optional_names
        if unknown:
            raise ValueError(f"{where} has unknown fields: {sorted(unknown)}")
        return data

    @staticmethod
    def version(data: Mapping[str, Any], *, where: str) -> int:
        """Require the contract's ``schema_version`` to be the current one."""
        version = data.get("schema_version")
        if version != SCHEMA_VERSION:
            raise ValueError(f"{where} schema_version must be {SCHEMA_VERSION}, got {version!r}")
        return SCHEMA_VERSION

    @staticmethod
    def text(data: Mapping[str, Any], key: str, *, where: str) -> str:
        value = data.get(key)
        if not isinstance(value, str):
            raise TypeError(f"{where}.{key} must be a string")
        return value

    @staticmethod
    def optional_text(data: Mapping[str, Any], key: str, *, where: str) -> str | None:
        value = data.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise TypeError(f"{where}.{key} must be a string or null")
        return value

    @staticmethod
    def integer(data: Mapping[str, Any], key: str, *, where: str) -> int:
        value = data.get(key)
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{where}.{key} must be an integer")
        return value

    @staticmethod
    def optional_integer(data: Mapping[str, Any], key: str, *, where: str) -> int | None:
        value = data.get(key)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int):
            raise TypeError(f"{where}.{key} must be an integer or null")
        return value

    @staticmethod
    def boolean(data: Mapping[str, Any], key: str, *, where: str) -> bool:
        value = data.get(key)
        if not isinstance(value, bool):
            raise TypeError(f"{where}.{key} must be a boolean")
        return value

    @staticmethod
    def uuid(data: Mapping[str, Any], key: str, *, where: str) -> UUID:
        value = JsonShape.text(data, key, where=where)
        try:
            return UUID(value)
        except ValueError as exc:
            raise ValueError(f"{where}.{key} is not a UUID: {value!r}") from exc

    @staticmethod
    def optional_uuid(data: Mapping[str, Any], key: str, *, where: str) -> UUID | None:
        if data.get(key) is None:
            return None
        return JsonShape.uuid(data, key, where=where)

    @staticmethod
    def items(data: Mapping[str, Any], key: str, *, where: str) -> tuple[Any, ...]:
        value = data.get(key)
        if isinstance(value, (str, bytes)) or not isinstance(value, Sequence):
            raise TypeError(f"{where}.{key} must be an array")
        return tuple(value)

    @staticmethod
    def encode(value: object) -> Any:
        """Project a contract value into JSON-native data."""
        to_json = getattr(value, "to_json", None)
        if callable(to_json):
            return to_json()
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, Enum):
            return value.value
        if isinstance(value, Mapping):
            return {str(key): JsonShape.encode(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [JsonShape.encode(item) for item in value]
        if value is None or isinstance(value, (str, bool, int, float)):
            return value
        raise TypeError(f"cannot encode {type(value).__name__} as JSON")

    @staticmethod
    def native(value: object, *, where: str) -> Any:
        """Require JSON-native data (no UUIDs, enums, dataclasses or bytes)."""
        if value is None or isinstance(value, (str, bool, int)):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"{where} must not contain NaN or infinity")
            return value
        if isinstance(value, Mapping):
            data: dict[str, Any] = {}
            for key, item in value.items():
                if not isinstance(key, str):
                    raise TypeError(f"{where} keys must be strings, got {key!r}")
                data[key] = JsonShape.native(item, where=f"{where}.{key}")
            return data
        if isinstance(value, (list, tuple)):
            return [
                JsonShape.native(item, where=f"{where}[{index}]")
                for index, item in enumerate(value)
            ]
        raise TypeError(f"{where} must be JSON-native, got {type(value).__name__}")

    @staticmethod
    def canonical(value: object) -> str:
        """A byte-stable rendering: sorted keys, no whitespace, UTF-8 text."""
        return json.dumps(
            JsonShape.encode(value),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
