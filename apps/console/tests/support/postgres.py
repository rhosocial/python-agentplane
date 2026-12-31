# apps/console/tests/support/postgres.py

"""The console's PostgreSQL scenarios, shaped like the activerecord backends.

A scenario is one server plus ``reset_database``: the test directory derives a
database name, the support code creates it with the library's own connection
classes, and the fixtures own the schema (tables created and dropped per test
through the typed DDL declarations).

The scenario file is read from ``CONSOLE_POSTGRES_SCENARIOS_CONFIG_PATH``, then a
git-ignored ``postgres_scenarios.local.yaml`` beside the tracked one, then the
tracked file. Values support ``${VAR}`` and ``${VAR:-fallback}``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from rhosocial.activerecord.backend.impl.postgres.backend import (
    AsyncPostgresBackend,
    PostgresBackend,
)
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

#: The variable a deployment or a CI job uses to point at its own scenario file.
ENV_NAME = "CONSOLE_POSTGRES_SCENARIOS_CONFIG_PATH"
#: The tracked default; it is public, so it never names a private server.
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "postgres_scenarios.yaml"

#: The database every PostgreSQL server ships with, for server-level work.
MAINTENANCE_DATABASE = "postgres"

DDL = ExecutionOptions(stmt_type=StatementType.DDL)

#: ``database`` and ``enabled`` configure the tests, not libpq.
SERVER_ONLY_KEYS = ("database", "enabled")

#: ``${NAME}`` and ``${NAME:-fallback}`` in the scenario file.
_EXPANSION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def config_path() -> Path:
    """The scenario file to read: environment, then a local override, then the default."""
    override = os.environ.get(ENV_NAME)
    if override:
        return Path(override)
    local = DEFAULT_PATH.with_name(DEFAULT_PATH.name.replace(".yaml", ".local.yaml"))
    return local if local.exists() else DEFAULT_PATH


def expand(text: str) -> str:
    """Expand environment references, keeping the configured fallback."""

    def replace(match: re.Match[str]) -> str:
        name, fallback = match.group(1), match.group(2)
        return os.environ.get(name, fallback if fallback is not None else "")

    return _EXPANSION.sub(replace, text)


class ScenarioConfig:
    """One scenario entry, environment-expanded."""

    @staticmethod
    def load(path: Path | None = None) -> dict[str, dict[str, Any]]:
        target = path or config_path()
        data = yaml.safe_load(expand(target.read_text(encoding="utf-8"))) or {}
        entries = data.get("scenarios")
        if not entries:
            raise ValueError(f"{target} defines no scenarios")
        return {
            name: {key: value for key, value in entry.items() if key not in SERVER_ONLY_KEYS}
            for name, entry in entries.items()
        }


SCENARIO_MAP = ScenarioConfig.load()
SCENARIOS = tuple(SCENARIO_MAP)


def identifier(name: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class PostgresScenario:
    """One server plus the backend classes; the test directory supplies the name."""

    name: str
    server: dict[str, Any]
    backend_class: Any = PostgresBackend
    async_backend_class: Any = AsyncPostgresBackend

    def make_config(self, database: str) -> Any:
        """The connection configuration for one database on this server."""
        return PostgresConnectionConfig(**self.server, database=database)

    def reset_database(self, database: str) -> None:
        """Drop and recreate ``database``, the way the activerecord tests do."""
        backend = self.backend_class(
            connection_config=PostgresConnectionConfig(**self.server, database=MAINTENANCE_DATABASE)
        )
        backend.connect()
        try:
            backend.execute(
                f"DROP DATABASE IF EXISTS {identifier(database)} WITH (FORCE)", (), options=DDL
            )
            backend.execute(f"CREATE DATABASE {identifier(database)}", (), options=DDL)
        finally:
            backend.disconnect()


def scenario(name: str | None = None) -> PostgresScenario:
    """The scenario ``name`` (the first one by default)."""
    selected = name or os.environ.get("CONSOLE_SCENARIO") or SCENARIOS[0]
    try:
        server = SCENARIO_MAP[selected]
    except KeyError:
        raise KeyError(f"unknown PostgreSQL scenario {selected!r}") from None
    return PostgresScenario(name=selected, server=server)


def all_scenarios() -> tuple[PostgresScenario, ...]:
    """Every declared scenario, in file order."""
    return tuple(
        PostgresScenario(name=name, server=server) for name, server in SCENARIO_MAP.items()
    )


__all__ = [
    "DDL",
    "ENV_NAME",
    "SCENARIO_MAP",
    "SCENARIOS",
    "PostgresScenario",
    "ScenarioConfig",
    "all_scenarios",
    "config_path",
    "expand",
    "identifier",
    "scenario",
]
