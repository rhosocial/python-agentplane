# tests/unit/test_task_manager.py
"""Task manager queue contracts: leases, retries, reclamation and stats."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from rhosocial.agentplane.task_space import (
    AsyncInMemoryTaskManager,
    InMemoryTaskManager,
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

T0 = datetime(2026, 2, 1, tzinfo=timezone.utc)


class QueueFixture:
    """Builds requests against one manager with a fixed base instant."""

    def __init__(self, manager: InMemoryTaskManager) -> None:
        self.manager = manager

    def enqueue(
        self,
        run_id: UUID | None = None,
        *,
        agent_id: str = "agent-1",
        now: datetime = T0,
        priority: int = 0,
        available_at: datetime | None = None,
        max_attempts: int = 3,
    ) -> UUID:
        identifier = run_id or uuid4()
        self.manager.enqueue(
            TaskEnqueueRequest(
                run_id=identifier,
                agent_id=agent_id,
                now=now,
                priority=priority,
                available_at=available_at,
                max_attempts=max_attempts,
            )
        )
        return identifier

    def claim(
        self,
        *,
        now: datetime = T0,
        worker_id: str = "worker-1",
        agent_id: str | None = None,
        lease_seconds: int = 60,
    ) -> UUID | None:
        entry = self.manager.claim(
            TaskClaimRequest(
                worker_id=worker_id,
                now=now,
                lease_seconds=lease_seconds,
                agent_id=agent_id,
            )
        )
        return None if entry is None else entry.run_id


def test_enqueue_registers_one_entry_and_rejects_duplicates() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    run_id = fixture.enqueue(priority=5, max_attempts=2)
    entry = fixture.manager.get(run_id)
    assert entry is not None
    assert entry.state is TaskQueueState.QUEUED
    assert entry.attempts == 0
    assert entry.lease is None
    assert entry.priority == 5
    assert fixture.manager.get(uuid4()) is None
    with pytest.raises(TaskQueueConflict):
        fixture.enqueue(run_id)
    assert fixture.claim(agent_id="other-agent") is None


def test_claim_honours_priority_availability_and_agent_filter() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    low = fixture.enqueue(priority=1)
    high = fixture.enqueue(priority=9)
    delayed = fixture.enqueue(priority=50, available_at=T0 + timedelta(minutes=5))
    later = fixture.enqueue(priority=50, agent_id="agent-2")

    assert fixture.claim(agent_id="agent-1") == high
    claimed = fixture.manager.get(high)
    assert claimed is not None and claimed.lease is not None
    assert claimed.attempts == 1
    assert claimed.lease.worker_id == "worker-1"

    assert fixture.claim(agent_id="agent-1") == low
    assert fixture.claim(agent_id="agent-1") is None
    assert fixture.claim(now=T0 + timedelta(minutes=5), agent_id="agent-1") == delayed
    assert fixture.claim(agent_id="agent-2") == later
    assert fixture.claim() is None


def test_heartbeat_extends_lease_and_fences_out_stale_tokens() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    run_id = fixture.enqueue()
    assert fixture.claim(lease_seconds=30) == run_id
    entry = fixture.manager.get(run_id)
    assert entry is not None and entry.lease is not None
    token = entry.lease.token
    assert entry.lease.expires_at == T0 + timedelta(seconds=30)

    renewed = fixture.manager.heartbeat(
        TaskHeartbeatRequest(
            run_id=run_id,
            lease_token=token,
            now=T0 + timedelta(seconds=20),
            lease_seconds=60,
        )
    )
    assert renewed.lease is not None
    assert renewed.lease.token == token
    assert renewed.lease.claimed_at == T0
    assert renewed.lease.expires_at == T0 + timedelta(seconds=80)

    with pytest.raises(TaskLeaseLost) as stale:
        fixture.manager.heartbeat(
            TaskHeartbeatRequest(
                run_id=run_id,
                lease_token="wrong-token",
                now=T0 + timedelta(seconds=25),
                lease_seconds=60,
            )
        )
    assert stale.value.reason == "lease token does not match"

    completed = fixture.manager.complete(
        TaskCompleteRequest(
            run_id=run_id,
            lease_token=token,
            now=T0 + timedelta(seconds=70),
        )
    )
    assert completed.state is TaskQueueState.COMPLETED
    assert completed.lease is None
    assert completed.finished_at == T0 + timedelta(seconds=70)
    with pytest.raises(TaskLeaseLost):
        fixture.manager.complete(
            TaskCompleteRequest(
                run_id=run_id,
                lease_token=token,
                now=T0 + timedelta(seconds=75),
            )
        )


def test_expired_lease_reclaims_until_attempts_are_exhausted() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    run_id = fixture.enqueue(max_attempts=2)

    assert fixture.claim(lease_seconds=10) == run_id
    first = fixture.manager.get(run_id)
    assert first is not None and first.lease is not None
    first_token = first.lease.token

    reclaimed = fixture.manager.reclaim_expired(TaskReclaimRequest(now=T0 + timedelta(seconds=10)))
    assert len(reclaimed) == 1
    assert reclaimed[0].state is TaskQueueState.QUEUED
    assert reclaimed[0].last_error == "lease expired"
    assert reclaimed[0].lease is None
    assert reclaimed[0].attempts == 1

    with pytest.raises(TaskLeaseLost) as expired:
        fixture.manager.heartbeat(
            TaskHeartbeatRequest(
                run_id=run_id,
                lease_token=first_token,
                now=T0 + timedelta(seconds=11),
                lease_seconds=10,
            )
        )
    assert expired.value.reason == "entry is queued, not claimed"

    assert fixture.claim(now=T0 + timedelta(seconds=12), lease_seconds=10) == run_id
    second = fixture.manager.get(run_id)
    assert second is not None and second.attempts == 2
    final = fixture.manager.reclaim_expired(TaskReclaimRequest(now=T0 + timedelta(seconds=22)))
    assert len(final) == 1
    assert final[0].state is TaskQueueState.FAILED
    assert final[0].finished_at == T0 + timedelta(seconds=22)
    assert fixture.claim(now=T0 + timedelta(seconds=30)) is None


def test_fail_requeues_retryable_errors_and_ends_non_retryable_ones() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    retryable = fixture.enqueue(max_attempts=2)
    fatal = fixture.enqueue(max_attempts=5, available_at=T0 + timedelta(seconds=35))

    assert fixture.claim(now=T0) == retryable
    entry = fixture.manager.get(retryable)
    assert entry is not None and entry.lease is not None
    requeued = fixture.manager.fail(
        TaskFailRequest(
            run_id=retryable,
            lease_token=entry.lease.token,
            now=T0 + timedelta(seconds=5),
            error="temporary outage",
            retryable=True,
            retry_delay_seconds=30,
        )
    )
    assert requeued.state is TaskQueueState.QUEUED
    assert requeued.last_error == "temporary outage"
    assert requeued.available_at == T0 + timedelta(seconds=35)
    assert requeued.attempts == 1
    assert fixture.claim(now=T0 + timedelta(seconds=34)) is None
    assert fixture.claim(now=T0 + timedelta(seconds=35)) == retryable

    entry = fixture.manager.get(retryable)
    assert entry is not None and entry.lease is not None
    exhausted = fixture.manager.fail(
        TaskFailRequest(
            run_id=retryable,
            lease_token=entry.lease.token,
            now=T0 + timedelta(seconds=40),
            error="still down",
        )
    )
    assert exhausted.state is TaskQueueState.FAILED
    assert exhausted.last_error == "still down"

    claimed = fixture.claim(now=T0 + timedelta(seconds=41))
    assert claimed == fatal
    entry = fixture.manager.get(fatal)
    assert entry is not None and entry.lease is not None
    aborted = fixture.manager.fail(
        TaskFailRequest(
            run_id=fatal,
            lease_token=entry.lease.token,
            now=T0 + timedelta(seconds=45),
            error="invalid input",
            retryable=False,
        )
    )
    assert aborted.state is TaskQueueState.FAILED
    assert aborted.attempts == 1


def test_requeue_and_cancel_guard_terminal_and_claimed_entries() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    run_id = fixture.enqueue(max_attempts=1)
    assert fixture.claim() == run_id
    with pytest.raises(TaskQueueConflict):
        fixture.manager.requeue(TaskRequeueRequest(run_id=run_id, now=T0))

    entry = fixture.manager.get(run_id)
    assert entry is not None and entry.lease is not None
    failed = fixture.manager.fail(
        TaskFailRequest(
            run_id=run_id,
            lease_token=entry.lease.token,
            now=T0 + timedelta(seconds=1),
            error="boom",
        )
    )
    assert failed.state is TaskQueueState.FAILED
    rearmed = fixture.manager.requeue(
        TaskRequeueRequest(run_id=run_id, now=T0 + timedelta(seconds=2), delay_seconds=5)
    )
    assert rearmed.state is TaskQueueState.QUEUED
    assert rearmed.attempts == 0
    assert rearmed.last_error == ""
    assert rearmed.available_at == T0 + timedelta(seconds=7)
    assert rearmed.finished_at is None

    cancelled = fixture.manager.cancel(
        TaskCancelRequest(run_id=run_id, now=T0 + timedelta(seconds=3), reason="withdrawn")
    )
    assert cancelled.state is TaskQueueState.CANCELLED
    assert cancelled.last_error == "withdrawn"
    assert cancelled.finished_at == T0 + timedelta(seconds=3)
    with pytest.raises(TaskQueueConflict):
        fixture.manager.cancel(TaskCancelRequest(run_id=run_id, now=T0 + timedelta(seconds=4)))

    completed_id = fixture.enqueue()
    assert fixture.claim(now=T0) == completed_id
    entry = fixture.manager.get(completed_id)
    assert entry is not None and entry.lease is not None
    fixture.manager.complete(
        TaskCompleteRequest(run_id=completed_id, lease_token=entry.lease.token, now=T0)
    )
    with pytest.raises(TaskQueueConflict):
        fixture.manager.requeue(TaskRequeueRequest(run_id=completed_id, now=T0))
    with pytest.raises(TaskQueueEntryNotFound):
        fixture.manager.requeue(TaskRequeueRequest(run_id=uuid4(), now=T0))


def test_entries_and_stats_reflect_queue_state() -> None:
    fixture = QueueFixture(InMemoryTaskManager())
    ready = fixture.enqueue(priority=1)
    delayed = fixture.enqueue(priority=2, available_at=T0 + timedelta(minutes=10))
    claimed = fixture.enqueue(priority=5)
    expired = fixture.enqueue(priority=4)
    done = fixture.enqueue(priority=3)

    assert fixture.claim(now=T0, lease_seconds=60) == claimed
    assert fixture.claim(now=T0, lease_seconds=1) == expired
    assert fixture.claim(now=T0, lease_seconds=60) == done
    entry = fixture.manager.get(done)
    assert entry is not None and entry.lease is not None
    fixture.manager.complete(
        TaskCompleteRequest(run_id=done, lease_token=entry.lease.token, now=T0)
    )

    stats = fixture.manager.stats(now=T0 + timedelta(seconds=30))
    assert stats.queued == 2
    assert stats.claimed == 2
    assert stats.completed == 1
    assert stats.ready == 1
    assert stats.active_leases == 1
    assert stats.expired_leases == 1
    assert stats.total == 5
    assert stats.count_for(TaskQueueState.FAILED) == 0

    queued = fixture.manager.entries(state=TaskQueueState.QUEUED)
    assert [entry.run_id for entry in queued] == [delayed, ready]
    assert fixture.manager.entries(agent_id="agent-1", limit=1)[0].run_id == claimed
    assert fixture.manager.entries(agent_id="missing") == ()


async def test_async_manager_matches_sync_rules() -> None:
    manager = AsyncInMemoryTaskManager()
    run_id = uuid4()
    await manager.enqueue(
        TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, max_attempts=1)
    )
    first = await manager.claim(TaskClaimRequest(worker_id="worker-1", now=T0, lease_seconds=10))
    assert first is not None and first.run_id == run_id
    assert first.lease is not None
    assert (
        await manager.claim(TaskClaimRequest(worker_id="worker-2", now=T0, lease_seconds=10))
        is None
    )
    reclaimed = await manager.reclaim_expired(TaskReclaimRequest(now=T0 + timedelta(seconds=10)))
    assert [entry.state for entry in reclaimed] == [TaskQueueState.FAILED]
    stats = await manager.stats(now=T0 + timedelta(seconds=11))
    assert stats.failed == 1
    assert (await manager.entries(state=TaskQueueState.FAILED))[0].run_id == run_id
    assert await manager.get(run_id) is not None


def test_an_enqueue_copies_the_run_annotations_and_no_transition_rewrites_them() -> None:
    """The entry carries the application's own fields, unchanged, to the end."""
    fixture = QueueFixture(InMemoryTaskManager())
    annotations = TaskRunAnnotations(values={"project": "nlq", "attempt": 1, "dry_run": False})
    run_id = uuid4()
    fixture.manager.enqueue(
        TaskEnqueueRequest(
            run_id=run_id,
            agent_id="agent-1",
            now=T0,
            max_attempts=1,
            annotations=annotations,
        )
    )
    entry = fixture.manager.get(run_id)
    assert entry is not None and entry.annotations == annotations
    assert entry.annotations.values == {"project": "nlq", "attempt": 1, "dry_run": False}

    claimed = fixture.manager.claim(
        TaskClaimRequest(worker_id="worker-1", now=T0, lease_seconds=10)
    )
    assert claimed is not None and claimed.run_id == run_id
    assert claimed.annotations == annotations
    assert claimed.lease is not None
    failed = fixture.manager.fail(
        TaskFailRequest(
            run_id=run_id,
            lease_token=claimed.lease.token,
            now=T0 + timedelta(seconds=1),
            error="boom",
            retryable=False,
        )
    )
    assert failed.annotations == annotations
    rearmed = fixture.manager.requeue(
        TaskRequeueRequest(run_id=run_id, now=T0 + timedelta(seconds=2), delay_seconds=5)
    )
    assert rearmed.annotations == annotations
    cancelled = fixture.manager.cancel(
        TaskCancelRequest(run_id=run_id, now=T0 + timedelta(seconds=3), reason="stop")
    )
    assert cancelled.annotations == annotations

    # An entry that never carried any reads as the empty container.
    plain = fixture.manager.get(fixture.enqueue())
    assert plain is not None and plain.annotations == TaskRunAnnotations()


async def test_async_manager_keeps_the_run_annotations() -> None:
    """Same rule on the asynchronous track."""
    manager = AsyncInMemoryTaskManager()
    annotations = TaskRunAnnotations(values={"project": "nlq"})
    run_id = uuid4()
    await manager.enqueue(
        TaskEnqueueRequest(run_id=run_id, agent_id="agent-1", now=T0, annotations=annotations)
    )
    entry = await manager.claim(TaskClaimRequest(worker_id="worker-1", now=T0, lease_seconds=10))
    assert entry is not None and entry.run_id == run_id
    assert entry.annotations == annotations
    assert entry.lease is not None
    completed = await manager.complete(
        TaskCompleteRequest(run_id=run_id, lease_token=entry.lease.token, now=T0)
    )
    assert completed.annotations == annotations
