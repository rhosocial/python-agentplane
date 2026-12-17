# src/rhosocial/agentplane/core/settings.py

"""The settings provider interface, and mapping -> dataclass.

The library never reads the environment: a deployment supplies a
``SettingsProvider`` (the console reads its system table, another process may
read a file or the environment) and one pure function turns the provider's
mapping into a settings dataclass. Entry points that do read the environment
live in :mod:`rhosocial.agentplane.deploy`.

This module is the neutral layer shared by both tracks: no I/O, no await.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import MISSING, fields, is_dataclass
from typing import Any, Protocol, TypeVar

from ..errors import ValidationError

_TSettings = TypeVar("_TSettings")
_TRUTHY = frozenset({"1", "true", "yes", "on"})


class SettingsProvider(Protocol):
    """A frozen source of configuration values, keyed by setting name."""

    def values(self) -> Mapping[str, Any]:
        """Every configured value; a missing key means "use the default"."""
        ...


def _coerce(raw: Any, annotation: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    if annotation in (bool, bool | None):
        return raw.strip().lower() in _TRUTHY
    if annotation in (int, int | None):
        return int(raw)
    if annotation in (float, float | None):
        return float(raw)
    return raw


def _field_types(settings_cls: type) -> dict[str, Any]:
    import sys
    import typing

    module = sys.modules.get(getattr(settings_cls, "__module__", ""), None)
    globalns = getattr(module, "__dict__", {}) if module else {}
    return typing.get_type_hints(settings_cls, globalns=globalns)


def settings_from_mapping(
    settings_cls: type[_TSettings],
    values: Mapping[str, Any],
    *,
    require: frozenset[str] | set[str] | None = None,
) -> _TSettings:
    """Instantiate a dataclass from field-name keyed values.

    Keys are the dataclass fields themselves (``port``), not a deployment's
    spelling of them (``APP_PORT``): each provider decides how its storage is
    named, and the environment provider is the one that adds a prefix. String
    values are coerced to the field's declared type; already-typed values (a
    JSON number read from a table) pass through.
    """
    if not is_dataclass(settings_cls):
        raise TypeError(f"{settings_cls!r} must be a dataclass")

    kwargs: dict[str, Any] = {}
    missing: list[str] = []
    hints = _field_types(settings_cls)
    for field in fields(settings_cls):
        raw = values.get(field.name)
        if raw is None or raw == "":
            if field.default is MISSING and field.default_factory is MISSING:
                missing.append(field.name)
            elif require and field.name in require:
                missing.append(field.name)
            continue
        kwargs[field.name] = _coerce(raw, hints.get(field.name, str))

    if missing:
        raise ValidationError(
            "missing required settings: " + ", ".join(sorted(missing)),
            details={"missing_variables": sorted(missing)},
        )
    return settings_cls(**kwargs)
