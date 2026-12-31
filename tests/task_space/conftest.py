# tests/task_space/conftest.py

"""The task-space storage group's database lifecycle.

This group is the framework's database-facing half, so its tests need a real
PostgreSQL server. The scenario file names the servers (see
``support/scenarios.py``); this module owns the database each scenario carries:

* **session setup**: drop and recreate the test database, then deploy the
  task-queue tables through the same named queries a deployment runs;
* **per test**: empty the queue rows, leaving the migration history intact, so
  every test starts from a known state;
* **session teardown**: drop the test database.

There is no skip: a database group that silently skips proves nothing. The CI
job supplies a PostgreSQL service container; a local run needs the scenario
file's server up.
"""

from __future__ import annotations

import asyncio
import sys
import warnings
from collections.abc import AsyncIterator, Iterator

import pytest
import pytest_asyncio

from rhosocial.agentplane.task_space_storage import (
    AsyncTaskQueueHistory,
    AsyncTaskQueueMigrator,
    AsyncTaskQueueStorageModule,
    TaskQueueHistory,
    TaskQueueMigrator,
    TaskQueueStorageModule,
)

if sys.platform == "win32":
    # psycopg's async connection cannot run on the proactor loop; the same
    # switch the sibling PostgreSQL projects make, harmless elsewhere.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", DeprecationWarning)
        _policy = asyncio.get_event_loop_policy()
        if not isinstance(_policy, asyncio.WindowsSelectorEventLoopPolicy):
            asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from .support.scenarios import PostgresScenario, scenario  # noqa: E402
from .support.schema import AsyncQueuedSchema, QueuedSchema


@pytest.fixture(scope="session")
def postgres_scenario() -> Iterator[PostgresScenario]:
    """One scenario with a freshly created test database."""
    current = scenario()
    current.reset_database()
    try:
        yield current
    finally:
        current.drop_database()


@pytest.fixture(scope="session")
def queue_storage(postgres_scenario: PostgresScenario) -> Iterator[TaskQueueStorageModule]:
    """A deployed module over the scenario's database, synchronous track."""
    module = TaskQueueStorageModule.create(postgres_scenario.sync_factory)
    with module.connection() as backend:
        TaskQueueMigrator(TaskQueueHistory(), QueuedSchema(backend).apply).migrate()
    try:
        yield module
    finally:
        module.close()


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def async_queue_storage(
    postgres_scenario: PostgresScenario,
) -> AsyncIterator[AsyncTaskQueueStorageModule]:
    """A deployed module over the scenario's database, asynchronous track."""
    module = await AsyncTaskQueueStorageModule.create(postgres_scenario.async_factory)
    async with module.connection() as backend:
        await AsyncTaskQueueMigrator(
            AsyncTaskQueueHistory(), AsyncQueuedSchema(backend).apply
        ).migrate()
    try:
        yield module
    finally:
        await module.close()
