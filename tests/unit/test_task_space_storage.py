# tests/unit/test_task_space_storage.py
"""The optional database-backed task manager: declarations, deployment and rules."""

from __future__ import annotations

import inspect
from collections.abc import AsyncIterator, Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from rhosocial.activerecord.backend.impl.sqlite.backend import AsyncSQLiteBackend, SQLiteBackend
from rhosocial.activerecord.backend.impl.sqlite.config import SQLiteConnectionConfig
from rhosocial.activerecord.backend.impl.sqlite.dialect import SQLiteDialect

from rhosocial.agentplane.task_space import (
    TaskCancelRequest,
    TaskClaimRequest,
    TaskCompleteRequest,
    TaskEnqueueRequest,
    TaskFailRequest,
    TaskHeartbeatRequest,
    TaskLeaseLost,
    TaskQueueConflict,
    TaskQueueEntryNotFound,
    TaskQueueState,
    TaskReclaimRequest,
    TaskRequeueRequest,
)
from rhosocial.agentplane.task_space_storage import (
    SCHEMA_MODULE,
    AsyncDatabaseTaskManager,
    AsyncTaskQueueHistory,
    AsyncTaskQueueStorageModule,
    DatabaseTaskManager,
    TaskQueueDDL,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigrations,
    TaskQueueStatements,
    TaskQueueStorageModule,
    TaskQueueTables,
)

from .task_queue_schema import AsyncQueuedSchema, QueuedSchema

T0 = datetime(2026, 2, 1, tzinfo=timezone.utc)


def later(seconds: int) -> datetime:
    """The base instant moved forward, for readable lease windows."""
    return T0 + timedelta(seconds=seconds)


def sqlite_dialect() -> SQLiteDialect:
    """A ready SQLite dialect; rendering needs no live connection."""
    return SQLiteDialect(version=(3, 45, 0))


def sync_factory(path: Path) -> Any:
    """One synchronous backend over one SQLite file."""
    return SQLiteBackend(connection_config=SQLiteConnectionConfig(database=str(path)))


def async_factory(path: Path) -> Any:
    """One asynchronous backend over one SQLite file."""
    return AsyncSQLiteBackend(connection_config=SQLiteConnectionConfig(database=str(path)))


@pytest.fixture
def storage(tmp_path: Path) -> Iterator[TaskQueueStorageModule]:
    module = TaskQueueStorageModule.create(lambda: sync_factory(tmp_path / "queue.db"))
    with module.connection() as backend:
        QueuedSchema(backend).provision()
    try:
        yield module
    finally:
        module.close()


@pytest.fixture
async def async_storage(tmp_path: Path) -> AsyncIterator[AsyncTaskQueueStorageModule]:
    module = await AsyncTaskQueueStorageModule.create(
        lambda: async_factory(tmp_path / "queue-async.db")
    )
    async with module.connection() as backend:
        await AsyncQueuedSchema(backend).provision()
    try:
        yield module
    finally:
        await module.close()


def test_named_queries_render_without_a_database() -> None:
    """Named queries are values: every statement renders before anything executes."""
    dialect = sqlite_dialect()
    creates = TaskQueueStatements.tables(dialect)
    assert tuple(statement.table.name for statement in creates) == TaskQueueTables.table_names()
    for statement in creates:
        sql, _params = statement.to_sql()
        assert sql.startswith("CREATE TABLE IF NOT EXISTS")
        assert f'"{statement.table.name}"' in sql
    indexes = TaskQueueStatements.indexes(dialect)
    assert len(indexes) == len(TaskQueueTables.INDEXES)
    assert {statement.table.name for statement in indexes} == {
        table for table, _name, _columns in TaskQueueTables.INDEXES
    }
    assert len({statement.index.name for statement in indexes}) == len(TaskQueueTables.INDEXES)
    unique = {(table, name) for table, name, _columns in TaskQueueTables.UNIQUE_INDEXES}
    for statement in indexes:
        key = (statement.table.name, statement.index.name)
        assert statement.unique == (key in unique)
        assert statement.if_not_exists is True


def test_named_queries_cover_every_declared_field() -> None:
    """The columns are written by hand, so the two sets must still agree."""
    assert TaskQueueDDL.guard_model_fields(sqlite_dialect()) == ()


def test_the_deployment_names_every_declared_expression() -> None:
    """A deployment runs the tables and then the indexes, through the backend CLI."""
    steps = TaskQueueDeployment.steps()
    tables = TaskQueueDeployment.table_steps()
    indexes = TaskQueueDeployment.index_steps()
    assert len(tables) == len(TaskQueueTables.table_names())
    assert len(indexes) == len(TaskQueueTables.INDEXES)
    assert steps == tables + indexes
    for step in steps:
        assert step.expression.startswith(f"{SCHEMA_MODULE}.")
        assert step.command("rhosocial.activerecord.backend.impl.sqlite").startswith(
            "python -m rhosocial.activerecord.backend.impl.sqlite named-expression "
        )
    assert TaskQueueDeployment.tables() == tuple(TaskQueueTables.table_names())
    commands = TaskQueueDeployment.commands("rhosocial.activerecord.backend.impl.postgres")
    assert len(commands) == len(steps)
    assert all("--param table=" in command for command in commands[len(tables) :])


def test_the_history_records_and_reports_versions(storage: TaskQueueStorageModule) -> None:
    """The version rows are ActiveRecord: a save, a read, and a plan."""
    history = TaskQueueHistory()
    with storage.connection():
        assert history.applied_versions() == set()
        first = TaskQueueMigrations.versioned(1)
        history.record(first, at=T0)
        assert history.applied_versions() == {1}
        assert history.pending() == ()
    assert TaskQueueMigrations.pending(set()) == TaskQueueMigrations.MIGRATIONS
    assert TaskQueueMigrations.latest_version() == 1
    with pytest.raises(KeyError):
        TaskQueueMigrations.versioned(99)


def test_entries_survive_a_reopen(tmp_path: Path) -> None:
    """The queue is a table, not a process: a new pool still sees the entry."""
    path = tmp_path / "durable.db"
    first = TaskQueueStorageModule.create(lambda: sync_factory(path))
    with first.connection() as backend:
        QueuedSchema(backend).provision()
    run_id = uuid4()
    try:
        DatabaseTaskManager(first).enqueue(
            TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, priority=7)
        )
    finally:
        first.close()
    second = TaskQueueStorageModule.create(lambda: sync_factory(path))
    try:
        assert second.ping() is True
        entry = DatabaseTaskManager(second).get(run_id)
        assert entry is not None
        assert entry.priority == 7
        assert entry.state is TaskQueueState.QUEUED
    finally:
        second.close()


def test_the_persistent_manager_enforces_the_queue_rules(
    storage: TaskQueueStorageModule,
) -> None:
    manager = DatabaseTaskManager(storage)

    low = uuid4()
    high = uuid4()
    manager.enqueue(
        TaskEnqueueRequest(
            run_id=low,
            agent_id="agent-1",
            now=T0,
            priority=1,
            available_at=later(120),
        )
    )
    manager.enqueue(
        TaskEnqueueRequest(run_id=high, agent_id="agent-1", now=T0, priority=9, max_attempts=2)
    )
    with pytest.raises(TaskQueueConflict):
        manager.enqueue(TaskEnqueueRequest(run_id=high, agent_id="agent-1", now=T0))

    claimed = manager.claim(TaskClaimRequest(worker_id="worker-1", now=T0, lease_seconds=10))
    assert claimed is not None and claimed.run_id == high
    assert claimed.lease is not None
    assert claimed.attempts == 1
    token = claimed.lease.token

    renewed = manager.heartbeat(
        TaskHeartbeatRequest(run_id=high, lease_token=token, now=later(5), lease_seconds=30)
    )
    assert renewed.lease is not None
    assert renewed.lease.token == token

    with pytest.raises(TaskLeaseLost) as stale:
        manager.heartbeat(TaskHeartbeatRequest(run_id=high, lease_token="wrong", now=later(6)))
    assert stale.value.reason == "lease token does not match"

    retried = manager.fail(
        TaskFailRequest(
            run_id=high,
            lease_token=token,
            now=later(7),
            error="temporary outage",
            retry_delay_seconds=5,
        )
    )
    assert retried.state is TaskQueueState.QUEUED
    assert retried.last_error == "temporary outage"
    assert retried.available_at == later(12)
    assert retried.attempts == 1

    assert manager.claim(TaskClaimRequest(worker_id="w", now=later(11))) is None
    second = manager.claim(TaskClaimRequest(worker_id="worker-2", now=later(13)))
    assert second is not None and second.run_id == high
    assert second.attempts == 2

    reclaimed = manager.reclaim_expired(TaskReclaimRequest(now=later(80)))
    assert [entry.state for entry in reclaimed] == [TaskQueueState.FAILED]
    assert reclaimed[0].last_error == "lease expired"

    assert manager.claim(TaskClaimRequest(worker_id="w", now=later(90))) is None
    other = manager.claim(TaskClaimRequest(worker_id="worker-3", now=later(121)))
    assert other is not None and other.run_id == low
    assert other.lease is not None
    completed = manager.complete(
        TaskCompleteRequest(run_id=low, lease_token=other.lease.token, now=later(122))
    )
    assert completed.state is TaskQueueState.COMPLETED
    assert completed.lease is None

    with pytest.raises(TaskQueueConflict):
        manager.requeue(TaskRequeueRequest(run_id=low, now=later(123)))
    with pytest.raises(TaskQueueEntryNotFound):
        manager.cancel(TaskCancelRequest(run_id=uuid4(), now=later(123)))

    stats = manager.stats(now=later(125))
    assert stats.completed == 1
    assert stats.failed == 1
    assert stats.total == 2
    assert stats.count_for(TaskQueueState.QUEUED) == 0
    assert manager.entries(state=TaskQueueState.QUEUED) == ()


def test_cancelling_and_requeueing_move_the_row(storage: TaskQueueStorageModule) -> None:
    manager = DatabaseTaskManager(storage)
    run_id = uuid4()
    manager.enqueue(TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0))
    entry = manager.claim(TaskClaimRequest(worker_id="w", now=T0, lease_seconds=10))
    assert entry is not None and entry.lease is not None
    failed = manager.fail(
        TaskFailRequest(
            run_id=run_id,
            lease_token=entry.lease.token,
            now=later(1),
            error="invalid input",
            retryable=False,
        )
    )
    assert failed.state is TaskQueueState.FAILED
    rearmed = manager.requeue(TaskRequeueRequest(run_id=run_id, now=later(2), delay_seconds=3))
    assert rearmed.state is TaskQueueState.QUEUED
    assert rearmed.attempts == 0
    assert rearmed.last_error == ""
    assert rearmed.finished_at is None
    cancelled = manager.cancel(TaskCancelRequest(run_id=run_id, now=later(3), reason="withdrawn"))
    assert cancelled.state is TaskQueueState.CANCELLED
    assert cancelled.last_error == "withdrawn"
    with pytest.raises(TaskQueueConflict):
        manager.cancel(TaskCancelRequest(run_id=run_id, now=later(4)))


def test_the_manager_tracks_are_paired() -> None:
    """The sync and async managers are twins with identical public methods."""
    sync_api = {
        name: "async" if inspect.iscoroutinefunction(value) else "sync"
        for name, value in DatabaseTaskManager.__dict__.items()
        if not name.startswith("_") and inspect.isfunction(value)
    }
    async_api = {
        name: "async" if inspect.iscoroutinefunction(value) else "sync"
        for name, value in AsyncDatabaseTaskManager.__dict__.items()
        if not name.startswith("_") and inspect.isfunction(value)
    }
    assert sync_api.keys() == async_api.keys()
    for name, kind in sync_api.items():
        assert kind == "sync", f"DatabaseTaskManager.{name} must be def"
        assert async_api[name] == "async", f"AsyncDatabaseTaskManager.{name} must be async def"


async def test_the_async_storage_and_manager_match_the_sync_ones(
    async_storage: AsyncTaskQueueStorageModule,
) -> None:
    assert await async_storage.ping() is True

    manager = AsyncDatabaseTaskManager(async_storage)
    run_id = uuid4()
    await manager.enqueue(
        TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, max_attempts=1)
    )
    with pytest.raises(TaskQueueConflict):
        await manager.enqueue(TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0))
    entry = await manager.claim(TaskClaimRequest(worker_id="w", now=T0, lease_seconds=10))
    assert entry is not None and entry.run_id == run_id
    assert entry.lease is not None
    assert await manager.claim(TaskClaimRequest(worker_id="w2", now=T0, lease_seconds=10)) is None
    reclaimed = await manager.reclaim_expired(TaskReclaimRequest(now=later(10)))
    assert [item.state for item in reclaimed] == [TaskQueueState.FAILED]
    stats = await manager.stats(now=later(11))
    assert stats.failed == 1
    assert await manager.get(run_id) is not None
    assert (await manager.entries(state=TaskQueueState.FAILED))[0].run_id == run_id

    history = AsyncTaskQueueHistory()
    async with async_storage.connection():
        assert await history.applied_versions() == set()
        await history.record(TaskQueueMigrations.versioned(1), at=T0)
        assert await history.applied_versions() == {1}
        assert await history.pending() == ()
