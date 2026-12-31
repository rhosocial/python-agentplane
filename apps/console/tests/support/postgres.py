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
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

CONFIG_PATH = Path(
    os.environ.get("CONSOLE_POSTGRES_SCENARIOS_CONFIG_PATH")
    or Path(__file__).resolve().parents[1] / "config" / "postgres_scenarios.yaml"
)

#: The database these tests own on the scenario's server.
DATABASE = "agentplane_console_test"
#: The database every PostgreSQL server has, for server-level connections.
MAINTENANCE_DATABASE = "postgres"

DDL_OPTIONS = ExecutionOptions(stmt_type=StatementType.DDL)

#: ``database`` and ``enabled`` are not connection parameters.
SERVER_ONLY_KEYS = ("database", "enabled")


def load_scenarios(path: Path = CONFIG_PATH) -> dict[str, dict[str, Any]]:
    """One server-parameter dict per scenario, environment-expanded."""
    text = os.path.expandvars(path.read_text(encoding="utf-8"))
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

    def backend(self) -> AsyncPostgresBackend:
        """One unconnected asynchronous backend on the console test database."""
        return AsyncPostgresBackend(connection_config=self.config())


def scenario(name: str | None = None) -> PostgresScenario:
    """The scenario ``name`` (the first one by default)."""
    selected = name or os.environ.get("CONSOLE_SCENARIO") or SCENARIOS[0]
    try:
        server = SCENARIO_MAP[selected]
    except KeyError:
        raise KeyError(f"unknown PostgreSQL scenario {selected!r}") from None
    return PostgresScenario(selected, server)
