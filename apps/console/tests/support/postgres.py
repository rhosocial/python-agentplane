# apps/console/tests/support/postgres.py

"""The console's PostgreSQL test scenarios.

A scenario describes a **server** only; the console tests own the database they
run against (``agentplane_console_test``) and drop it when the session ends.
Maintenance connections use the ``postgres`` database every server ships with,
because a connection cannot drop the database it is using.

The scenario file is read from ``CONSOLE_POSTGRES_SCENARIOS_CONFIG_PATH`` or
``tests/config/postgres_scenarios.yaml``; values support ``${ENV_VAR}``.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

#: The variable a deployment or a CI job uses to point at its own scenario file.
ENV_NAME = "CONSOLE_POSTGRES_SCENARIOS_CONFIG_PATH"
#: The tracked default; it is public, so it never names a private server.
DEFAULT_PATH = Path(__file__).resolve().parents[1] / "config" / "postgres_scenarios.yaml"


def config_path() -> Path:
    """The scenario file to read: environment, then a local override, then the default.

    ``postgres_scenarios.local.yaml`` next to the tracked file is git-ignored and
    is where a developer's own server lives.
    """
    override = os.environ.get(ENV_NAME)
    if override:
        return Path(override)
    local = DEFAULT_PATH.with_name(DEFAULT_PATH.name.replace(".yaml", ".local.yaml"))
    return local if local.exists() else DEFAULT_PATH


CONFIG_PATH = config_path()

#: The database these tests own on the scenario's server.
DATABASE = "agentplane_console_test"
#: The database every PostgreSQL server has, for server-level connections.
MAINTENANCE_DATABASE = "postgres"

DDL_OPTIONS = ExecutionOptions(stmt_type=StatementType.DDL)

#: ``database`` and ``enabled`` are not connection parameters.
SERVER_ONLY_KEYS = ("database", "enabled")

#: ``${NAME}`` and ``${NAME:-fallback}`` in the scenario file.
_EXPANSION = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")


def expand(text: str) -> str:
    """Expand environment references, keeping the configured fallback."""

    def replace(match: re.Match[str]) -> str:
        name, fallback = match.group(1), match.group(2)
        return os.environ.get(name, fallback if fallback is not None else "")

    return _EXPANSION.sub(replace, text)


def load_scenarios(path: Path = CONFIG_PATH) -> dict[str, dict[str, Any]]:
    """One server-parameter dict per scenario, environment-expanded."""
    text = expand(path.read_text(encoding="utf-8"))
    data = yaml.safe_load(text) or {}
    entries = data.get("scenarios")
    if not entries:
        raise ValueError(f"{path} defines no scenarios")
    return {
        name: {key: value for key, value in entry.items() if key not in SERVER_ONLY_KEYS}
        for name, entry in entries.items()
    }


SCENARIO_MAP = load_scenarios()
SCENARIOS = tuple(SCENARIO_MAP)


def identifier(name: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class PostgresScenario:
    """One server plus the console's test database on it."""

    name: str
    server: dict[str, Any]
    database: str = DATABASE

    def server_backend(self) -> Any:
        """A connected asynchronous backend on the maintenance database."""
        return AsyncPostgresBackend(
            connection_config=PostgresConnectionConfig(**self.server, database=MAINTENANCE_DATABASE)
        )

    def config(self) -> PostgresConnectionConfig:
        """The connection configuration of the console's test database."""
        return PostgresConnectionConfig(**self.server, database=self.database)

    def backend(self, config: Any = None) -> AsyncPostgresBackend:
        """One unconnected asynchronous backend on the console test database."""
        return AsyncPostgresBackend(connection_config=config or self.config())


def scenario(name: str | None = None) -> PostgresScenario:
    """The scenario ``name`` (the first one by default)."""
    selected = name or os.environ.get("CONSOLE_SCENARIO") or SCENARIOS[0]
    try:
        server = SCENARIO_MAP[selected]
    except KeyError:
        raise KeyError(f"unknown PostgreSQL scenario {selected!r}") from None
    return PostgresScenario(selected, server)
