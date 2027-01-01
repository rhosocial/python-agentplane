# tests/task_space/test_queue_storage.py
"""The database-backed task manager: declarations, deployment and queue rules."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

import pytest
from rhosocial.activerecord.backend.impl.postgres.config import PostgresConnectionConfig
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.agentplane.models.task_space import (
    AsyncDatabaseTaskManager,
    AsyncTaskQueueHistory,
    AsyncTaskQueueStorageModule,
    DatabaseTaskManager,
    QueueUpdates,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigration,
    TaskQueueMigrationRecord,
    TaskQueueMigrations,
    TaskQueueMigrator,
    TaskQueueStorageModule,
    TaskQueueTables,
    TaskRunQueueRecord,
)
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
    TaskRunAnnotations,
)

from .support.scenarios import PostgresScenario
from .support.schema import QueuedSchema

T0 = datetime(2026, 2, 1, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def clean_queue(queue_storage: TaskQueueStorageModule) -> Iterator[None]:
    """Empty the queue rows before each test; the declared migrations stay.

    The two declared migrations (1 and 2) are applied for the session and stay
    in the history; rows an application records for its own extensions (version
    3 and up) are the ones a test must not inherit.
    """
    with queue_storage.connection():
        TaskRunQueueRecord.query().where(TaskRunQueueRecord.c.id >= 1).delete_all()
        TaskQueueMigrationRecord.query().where(TaskQueueMigrationRecord.c.version >= 3).delete_all()
    yield
    with queue_storage.connection():
        TaskRunQueueRecord.query().where(TaskRunQueueRecord.c.id >= 1).delete_all()
        TaskQueueMigrationRecord.query().where(TaskQueueMigrationRecord.c.version >= 3).delete_all()


def later(seconds: int) -> datetime:
    """The base instant moved forward, for readable lease windows."""
    return T0 + timedelta(seconds=seconds)


def postgres_dialect() -> PostgresDialect:
    """A ready PostgreSQL dialect; rendering needs no live connection."""
    return PostgresDialect()


def test_the_migrator_runs_deployment_steps_and_records_versions(
    queue_storage: TaskQueueStorageModule,
) -> None:
    """The migrator decides order and bookkeeping; the caller runs the steps."""
    with queue_storage.connection():
        history = TaskQueueHistory()
        migrator = TaskQueueMigrator(history, lambda step: None)
        assert history.applied_versions() == {1, 2}
        assert migrator.migrate() == ()
        assert history.pending() == ()

    applied: list[Any] = []
    first = TaskQueueMigrations.versioned(1)
    TaskQueueMigrator(TaskQueueHistory(), applied.append).apply(first)
    assert applied == list(TaskQueueDeployment.steps_for(first))
    assert applied[:2] == list(TaskQueueDeployment.table_steps())

    # The annotations column arrives in one ALTER, not by recreating the table.
    second = TaskQueueMigrations.versioned(2)
    altered: list[Any] = []
    TaskQueueMigrator(TaskQueueHistory(), altered.append).apply(second)
    assert altered[0].parameters == (("table", "task_run_queue"), ("column", "annotations"))
    assert altered[1:] == list(TaskQueueDeployment.index_steps())


def test_the_history_records_and_reports_versions(
    queue_storage: TaskQueueStorageModule,
) -> None:
    """The version rows are ActiveRecord: a save, a read, and a plan."""
    history = TaskQueueHistory()
    with queue_storage.connection():
        assert history.applied_versions() == {1, 2}
        assert history.pending() == ()
        history.record(TaskQueueMigration(version=7, name="an application extension"), at=T0)
        assert history.applied_versions() == {1, 2, 7}
        assert history.pending() == ()
    assert TaskQueueMigrations.pending(set()) == TaskQueueMigrations.MIGRATIONS
    assert TaskQueueMigrations.latest_version() == 2
    with pytest.raises(KeyError):
        TaskQueueMigrations.versioned(99)


def test_a_fresh_database_reports_its_tables_as_missing(
    postgres_scenario: PostgresScenario,
) -> None:
    """Readiness is an ActiveRecord question: no deployment, no tables, not ready."""
    empty_name = f"{postgres_scenario.database}_empty"
    admin_config = PostgresConnectionConfig(**postgres_scenario.server, database="postgres")
    admin = postgres_scenario.backing(connection_config=admin_config)
    admin.connect()
    try:
        admin.execute(f'DROP DATABASE IF EXISTS "{empty_name}" WITH (FORCE)', ())
        admin.execute(f'CREATE DATABASE "{empty_name}"', ())
        module = TaskQueueStorageModule.create(
            lambda: postgres_scenario.backing(
                connection_config=PostgresConnectionConfig(
                    **postgres_scenario.server, database=empty_name
                )
            )
        )
        try:
            assert module.ping() is False
            assert module.missing_tables() == TaskQueueTables.table_names()
        finally:
            module.close()
    finally:
        admin.execute(f'DROP DATABASE IF EXISTS "{empty_name}" WITH (FORCE)', ())
        admin.disconnect()


def test_entries_survive_a_reopen(
    postgres_scenario: PostgresScenario, queue_storage: TaskQueueStorageModule
) -> None:
    """The queue is a table, not a process: a new pool still sees the entry."""
    run_id = uuid4()
    DatabaseTaskManager(queue_storage).enqueue(
        TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, priority=7)
    )
    second = TaskQueueStorageModule.create(postgres_scenario.sync_factory)
    try:
        assert second.ping() is True
        entry = DatabaseTaskManager(second).get(run_id)
        assert entry is not None
        assert entry.priority == 7
        assert entry.state is TaskQueueState.QUEUED
    finally:
        second.close()


def test_annotations_survive_every_queue_transition(
    queue_storage: TaskQueueStorageModule,
) -> None:
    """The application fields are one text column, copied and never rewritten."""
    manager = DatabaseTaskManager(queue_storage)
    annotations = TaskRunAnnotations(values={"project": "nlq", "attempt": 2, "dry_run": False})
    run_id = uuid4()
    manager.enqueue(
        TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, annotations=annotations)
    )
    entry = manager.get(run_id)
    assert entry is not None
    assert entry.annotations == annotations
    assert entry.annotations.values == {"project": "nlq", "attempt": 2, "dry_run": False}

    claimed = manager.claim(TaskClaimRequest(worker_id="w", now=T0, lease_seconds=10))
    assert claimed is not None and claimed.run_id == run_id
    assert claimed.annotations == annotations
    assert claimed.lease is not None
    completed = manager.complete(
        TaskCompleteRequest(run_id=run_id, lease_token=claimed.lease.token, now=later(1))
    )
    assert completed.annotations == annotations

    assert manager.get(uuid4()) is None
    plain = uuid4()
    manager.enqueue(TaskEnqueueRequest(run_id=plain, agent_id="agent-1", now=T0))
    entry = manager.get(plain)
    assert entry is not None and entry.annotations == TaskRunAnnotations()
    with queue_storage.connection():
        row = TaskRunQueueRecord.query().where(TaskRunQueueRecord.c.run_id == str(plain)).one()
    assert row is not None and row.annotations == "{}"


def test_the_persistent_manager_enforces_the_queue_rules(
    queue_storage: TaskQueueStorageModule,
) -> None:
    manager = DatabaseTaskManager(queue_storage)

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


def test_cancelling_and_requeueing_move_the_row(
    queue_storage: TaskQueueStorageModule,
) -> None:
    manager = DatabaseTaskManager(queue_storage)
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


def test_a_lost_claim_race_rereads_the_queue(
    queue_storage: TaskQueueStorageModule, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A claim whose row moved under it re-reads instead of failing or stealing."""
    manager = DatabaseTaskManager(queue_storage)
    first = uuid4()
    second = uuid4()
    manager.enqueue(TaskEnqueueRequest(run_id=first, agent_id="agent-1", now=T0, priority=9))
    manager.enqueue(TaskEnqueueRequest(run_id=second, agent_id="agent-1", now=T0, priority=1))

    with queue_storage.connection():
        stale = TaskRunQueueRecord.query().where(TaskRunQueueRecord.c.run_id == str(first)).one()
    other = DatabaseTaskManager(queue_storage).claim(
        TaskClaimRequest(worker_id="worker-other", now=T0, lease_seconds=30)
    )
    assert other is not None and other.run_id == first
    assert stale is not None

    class StaleQuery:
        """Hands back the row read before the race, as a lost claim would."""

        def __init__(self, record: Any) -> None:
            self._record = record

        def one(self) -> Any:
            return self._record

    real = QueueUpdates.candidates
    calls = {"count": 0}

    def candidates(model: Any, *, now: datetime, agent_id: str | None) -> Any:
        calls["count"] += 1
        if calls["count"] == 1:
            return StaleQuery(stale)
        return real(model, now=now, agent_id=agent_id)

    monkeypatch.setattr(QueueUpdates, "candidates", candidates)
    claimed = manager.claim(TaskClaimRequest(worker_id="worker-1", now=T0, lease_seconds=10))
    assert claimed is not None
    assert claimed.run_id == second
    assert claimed.attempts == 1
    assert claimed.lease is not None
    kept = manager.get(first)
    assert kept is not None and kept.lease is not None
    assert kept.lease.worker_id == "worker-other"


async def test_the_async_storage_and_manager_match_the_sync_ones(
    async_queue_storage: AsyncTaskQueueStorageModule,
) -> None:
    assert await async_queue_storage.ping() is True

    manager = AsyncDatabaseTaskManager(async_queue_storage)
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
    async with async_queue_storage.connection():
        assert await history.applied_versions() == {1, 2}
        assert await history.pending() == ()


__all__ = ["QueuedSchema"]
