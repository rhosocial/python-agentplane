# apps/console/tests/test_schema_provisioning.py
"""The console's deployment step: create ``system_settings`` once, on PostgreSQL.

The console targets PostgreSQL only, so these tests run against the scenario in
``tests/config/postgres_scenarios.yaml``. The database is created here and
dropped when the session ends; each test starts with the table absent, because
the provisioning step is exactly "create it when it is not there".

PostgreSQL refuses ``CREATE TABLE IF NOT EXISTS``, so the idempotency lives in
the provisioning step (an introspector guard), not in the clause: a second run
answers "already present" and writes nothing.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.schema import (  # noqa: E402
    SchemaModules,
    SchemaProvisioner,
)

from .support.postgres import (  # noqa: E402
    DDL_OPTIONS,  # noqa: E402
    PostgresScenario,
    identifier,
    scenario,
)


@pytest.fixture(scope="session")
def postgres_scenario() -> PostgresScenario:
    """One scenario with a freshly created console database."""
    current = scenario()
    admin = current.server_backend()
    admin.connect()
    try:
        admin.execute(
            f"DROP DATABASE IF EXISTS {identifier(current.database)} WITH (FORCE)",
            (),
            options=DDL_OPTIONS,
        )
        admin.execute(
            f"CREATE DATABASE {identifier(current.database)}",
            (),
            options=DDL_OPTIONS,
        )
    finally:
        admin.disconnect()
    try:
        yield current
    finally:
        admin.connect()
        try:
            admin.execute(
                f"DROP DATABASE IF EXISTS {identifier(current.database)} WITH (FORCE)",
                (),
                options=DDL_OPTIONS,
            )
        finally:
            admin.disconnect()


@pytest_asyncio.fixture
async def backend(postgres_scenario: PostgresScenario) -> AsyncIterator[Any]:
    """A connected PostgreSQL backend with the console table absent."""
    storage = postgres_scenario.backend()
    await storage.connect()
    try:
        await storage.execute(
            f"DROP TABLE IF EXISTS {identifier('system_settings')}",
            (),
            options=DDL_OPTIONS,
        )
        storage.introspector.clear_cache()
        yield storage
    finally:
        await storage.disconnect()


class TestSchemaModules:
    def test_the_console_has_a_postgres_module(self) -> None:
        assert SchemaModules.BY_DIALECT["postgres"].endswith("schema.impl.postgres")

    def test_a_dialect_without_a_module_is_refused(self) -> None:
        class Unknown:
            name = "oracle"

        with pytest.raises(ValueError, match="no console schema module"):
            SchemaModules.for_dialect(Unknown())


class TestSchemaProvisioner:
    async def test_the_first_run_creates_the_table(self, backend: Any) -> None:
        assert await SchemaProvisioner(backend).provision() is True
        assert await backend.introspector.table_exists("system_settings")

    async def test_the_second_run_writes_nothing(self, backend: Any) -> None:
        assert await SchemaProvisioner(backend).provision() is True

        assert await SchemaProvisioner(backend).provision() is False
        assert await backend.introspector.table_exists("system_settings")

    async def test_the_table_name_comes_from_the_backends_module(self, backend: Any) -> None:
        assert SchemaProvisioner(backend).table_name == "system_settings"
