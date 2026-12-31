# tests/task_space/support/scenarios.py

"""The PostgreSQL test scenarios of the task-space storage group.

The scenario file holds **server** parameters only; the logical database name
comes from this module, so one scenario maps to one server and the tests own its
database lifecycle:

* ``reset_database`` drops and recreates the test database (maintenance runs on
  the ``postgres`` database every server ships with, because a connection cannot
  drop the database it is using);
* ``drop_database`` removes it when the session ends.

The synchronous and asynchronous factories both read the same entry, so the two
tracks run against identical servers. No scenario is a skip: a group whose job
is a database must fail loudly when the database is absent, and the CI job
provides it as a service container.
"""

from __future__ import annotations

import os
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

CONFIG_PATH = Path(
    os.environ.get("TASK_SPACE_POSTGRES_SCENARIOS_CONFIG_PATH")
    or Path(__file__).resolve().parents[1] / "config" / "postgres_scenarios.yaml"
)

#: The test database this group owns on each scenario's server.
DATABASE = "agentplane_task_space_test"

#: The database every PostgreSQL server has, for server-level connections.
MAINTENANCE_DATABASE = "postgres"

DDL_OPTIONS = ExecutionOptions(stmt_type=StatementType.DDL)

#: ``database`` and ``enabled`` are not connection parameters.
SERVER_ONLY_KEYS = ("database", "enabled")


class ScenarioConfig:
    """One scenario entry, with ``${ENV_VAR}`` values expanded at load time."""

    @staticmethod
    def load(path: Path = CONFIG_PATH) -> dict[str, dict[str, Any]]:
        text = path.read_text(encoding="utf-8")
        data = yaml.safe_load(os.path.expandvars(text)) or {}
        entries = data.get("scenarios")
        if not entries:
            raise ValueError(f"{path} defines no scenarios")
        return {
            name: {key: value for key, value in entry.items() if key not in SERVER_ONLY_KEYS}
            for name, entry in entries.items()
        }


SCENARIO_MAP = ScenarioConfig.load()
SCENARIOS = tuple(SCENARIO_MAP)


def scenario(name: str | None = None) -> PostgresScenario:
    """The scenario ``name`` (the first one by default)."""
    selected = name or os.environ.get("TASK_SPACE_SCENARIO") or SCENARIOS[0]
    try:
        server = SCENARIO_MAP[selected]
    except KeyError:
        raise KeyError(f"unknown PostgreSQL scenario {selected!r}") from None
    return PostgresScenario(selected, server)


def identifier(name: str) -> str:
    """Quote a PostgreSQL identifier."""
    return '"' + name.replace('"', '""') + '"'


@dataclass(frozen=True)
class PostgresScenario:
    """One server plus the backend classes and the group's database name."""

    name: str
    server: dict[str, Any]
    backing: Any = PostgresBackend
    async_backing: Any = AsyncPostgresBackend
    database: str = DATABASE

    def server_backend(self) -> Any:
        """A connected backend on the maintenance database."""
        backend = self.backing(
            connection_config=PostgresConnectionConfig(**self.server, database=MAINTENANCE_DATABASE)
        )
        backend.connect()
        return backend

    def reset_database(self) -> None:
        """Drop and recreate the group's database; the tests start from empty."""
        backend = self.server_backend()
        try:
            backend.execute(
                f"DROP DATABASE IF EXISTS {identifier(self.database)} WITH (FORCE)",
                (),
                options=DDL_OPTIONS,
            )
            backend.execute(
                f"CREATE DATABASE {identifier(self.database)}",
                (),
                options=DDL_OPTIONS,
            )
        finally:
            backend.disconnect()

    def drop_database(self) -> None:
        """Remove the group's database at the end of the session."""
        backend = self.server_backend()
        try:
            backend.execute(
                f"DROP DATABASE IF EXISTS {identifier(self.database)} WITH (FORCE)",
                (),
                options=DDL_OPTIONS,
            )
        finally:
            backend.disconnect()

    def sync_config(self) -> PostgresConnectionConfig:
        """The connection configuration of the test database (both tracks use it)."""
        return PostgresConnectionConfig(**self.server, database=self.database)

    def sync_factory(self) -> Any:
        """One unconnected synchronous backend on the test database."""
        return PostgresBackend(connection_config=self.sync_config())

    def async_factory(self) -> Any:
        """One unconnected asynchronous backend on the test database."""
        return AsyncPostgresBackend(connection_config=self.sync_config())
