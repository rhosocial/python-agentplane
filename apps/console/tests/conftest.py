# apps/console/tests/conftest.py

"""The console test tree's database fixtures, shaped like the activerecord ones.

A scenario is a server; the test directory owns a database it resets once and
tables it recreates per test. Table DDL comes from the console's own typed
declaration and from ``rhosocial.user.models.impl.postgres.schema`` -- no SQL is written here.

The database group fails when no server answers; the CI job supplies one.
"""

from __future__ import annotations

import asyncio
import selectors
import sys
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
import pytest_asyncio
from rhosocial.agentplane_console.models import SchemaModules
from rhosocial.user.models.audit.models import AsyncAuditLog
from rhosocial.user.models.identity.models import AsyncUser
from rhosocial.user.models.impl.postgres.schema import create_all_async, drop_all_async

from .support.postgres import DDL, PostgresScenario, all_scenarios

if sys.platform == "win32":

    def pytest_asyncio_loop_factories(config, item):
        """Give async tests the event loop psycopg's async mode requires."""
        return {"selector": lambda: asyncio.SelectorEventLoop(selectors.SelectSelector())}


def _database_name() -> str:
    """The database this test directory owns, named after the directory."""
    return "test_" + Path(__file__).parent.name


@pytest.fixture(scope="session", params=all_scenarios(), ids=lambda scenario: scenario.name)
def backend_scenario(request: pytest.FixtureRequest) -> PostgresScenario:
    """The scenario these tests run against; its id is the scenario name."""
    scenario: PostgresScenario = request.param
    return scenario


@pytest.fixture(scope="session")
def database_config(backend_scenario: PostgresScenario) -> tuple[PostgresScenario, str]:
    """The scenario and the directory's database name."""
    return backend_scenario, _database_name()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def database(
    database_config: tuple[PostgresScenario, str],
) -> AsyncIterator[object]:
    """The directory's database, prepared once for the whole session."""
    scenario, name = database_config
    scenario.reset_database(name)
    backend = scenario.async_backend_class(connection_config=scenario.make_config(name))
    await backend.connect()
    await backend.introspect_and_adapt()
    yield backend
    await backend.disconnect()


@pytest_asyncio.fixture(loop_scope="session", autouse=True)
async def schema(database: object) -> AsyncIterator[None]:
    """Recreate the identity tables and the console table before every test."""
    await create_all_async(database, sources=(AsyncUser, AsyncAuditLog), skip_existing=True)
    definitions = SchemaModules.for_dialect(database.dialect)
    create_sql, create_params = definitions.system_settings(database.dialect).to_sql()
    await database.execute(create_sql, create_params, options=DDL)
    AsyncUser.__backend__ = database
    AsyncAuditLog.__backend__ = database
    try:
        yield
    finally:
        drop_sql, drop_params = definitions.system_settings_drop(database.dialect).to_sql()
        await database.execute(drop_sql, drop_params, options=DDL)
        await drop_all_async(database, sources=(AsyncUser, AsyncAuditLog))
