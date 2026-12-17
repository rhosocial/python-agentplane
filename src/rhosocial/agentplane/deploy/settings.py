# src/rhosocial/agentplane/deploy/settings.py

"""Environment -> settings, for deployment entry points only.

The core library takes configuration as objects (:class:`SettingsProvider`);
this module is the explicit adapter that reads ``os.environ`` for the
processes whose whole job is to start something. Keeping every read here is
what lets the rest of the library stay free of the environment.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import fields
from pathlib import Path
from typing import Any, TypeVar

from ..core.settings import SettingsProvider, settings_from_mapping

_TSettings = TypeVar("_TSettings")


class EnvironmentSettings(SettingsProvider):
    """The process environment as one provider.

    ``environ`` is injectable so a test never depends on the real one.
    """

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self._environ = environ

    def values(self) -> Mapping[str, Any]:
        return dict(os.environ if self._environ is None else self._environ)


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


def settings_from_env(
    settings_cls: type[_TSettings],
    prefix: str,
    *,
    require: frozenset[str] | set[str] | None = None,
) -> _TSettings:
    """Instantiate a dataclass from ``{PREFIX}_{FIELD_NAME}`` variables."""
    prefix = prefix.rstrip("_").upper()
    environ = os.environ
    values: dict[str, str] = {}
    for field in fields(settings_cls):
        name = f"{prefix}_{field.name.upper()}"
        if name in environ:
            values[field.name] = environ[name]
    return settings_from_mapping(settings_cls, values, require=require)
