# src/rhosocial/agentplane/core/settings.py

"""Environment variables -> dataclass, once per process.

Values are read once; every module goes through the app's settings object
instead of reading ``os.environ`` itself. This is the neutral layer shared by
both tracks (no I/O beyond dotenv/parse, no await).
"""

from __future__ import annotations

import os
from dataclasses import MISSING, fields, is_dataclass
from pathlib import Path
from typing import Any, TypeVar

from ..errors import ValidationError

_TSettings = TypeVar("_TSettings")
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def load_dotenv(start: Path | None = None) -> None:
    """Load the first ``.env`` found walking up from ``start`` (default CWD)."""
    current = (start or Path.cwd()).resolve()
    for candidate in (current, *current.parents):
        env_file = candidate / ".env"
        if env_file.is_file():
            for raw_line in env_file.read_text(encoding="utf-8").splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                key = key.strip()
                value = value.strip().strip("'\"")
                if key and key not in os.environ:
                    os.environ.setdefault(key, value)
            return


def _coerce(raw: str, annotation: Any) -> Any:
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


def settings_from_env(
    settings_cls: type[_TSettings],
    prefix: str,
    *,
    require: frozenset[str] | set[str] | None = None,
) -> _TSettings:
    """Instantiate a dataclass from ``{PREFIX}_{FIELD_NAME}`` variables."""
    if not is_dataclass(settings_cls):
        raise TypeError(f"{settings_cls!r} must be a dataclass")

    kwargs: dict[str, Any] = {}
    missing: list[str] = []
    hints = _field_types(settings_cls)
    for field in fields(settings_cls):
        name = f"{prefix}_{field.name.upper()}"
        raw = os.environ.get(name, "").strip()
        if not raw:
            if field.default is not MISSING or field.default_factory is not MISSING:
                if require and field.name in require:
                    missing.append(name)
                continue
            missing.append(name)
            continue
        kwargs[field.name] = _coerce(raw, hints.get(field.name, str))

    if missing:
        raise ValidationError(
            "missing required settings: " + ", ".join(sorted(missing)),
            details={"missing_variables": sorted(missing), "prefix": prefix},
        )
    return settings_cls(**kwargs)
