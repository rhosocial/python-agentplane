# src/rhosocial/agentplane/task_space/queue.py

"""Neutral queue ledger: the scheduling rules behind every task manager.

The ledger keeps one :class:`TaskQueueEntry` per run and implements the whole
queue state machine in memory. Claims are exclusive: picking an entry mints a
new lease token and increments ``attempts``. Every mutation afterwards
(heartbeat, complete, fail) must present that token and act before the lease
expires; a stale worker is refused with ``TaskLeaseLost`` so two workers can
never commit the same attempt.

Database-backed managers implement these same rules transactionally against
their own tables; the in-memory adapters in :mod:`testing` wrap this ledger
directly.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from uuid import UUID

from .manager import (
    TaskCancelRequest,
    TaskClaimRequest,
    TaskCompleteRequest,
    TaskEnqueueRequest,
    TaskFailRequest,
    TaskHeartbeatRequest,
    TaskLease,
    TaskLeaseLost,
    TaskLeaseRules,
    TaskQueueConflict,
    TaskQueueEntry,
    TaskQueueEntryNotFound,
    TaskQueueState,
    TaskQueueStats,
    TaskReclaimRequest,
    TaskRequeueRequest,
)

#: The ``last_error`` recorded when an expired lease is reclaimed.
LEASE_EXPIRED_ERROR = TaskLeaseRules.EXPIRED_ERROR


class TaskQueueLedger:
    """In-memory scheduling state with the contract's lease and retry rules."""

    def __init__(self) -> None:
        self._entries: dict[UUID, TaskQueueEntry] = {}

    @staticmethod
    def replace(entry: TaskQueueEntry, **changes: object) -> TaskQueueEntry:
        data = entry.model_dump(mode="python")
        data.update(changes)
        return TaskQueueEntry.model_validate(data)

    def _require(self, run_id: UUID) -> TaskQueueEntry:
        entry = self._entries.get(run_id)
        if entry is None:
            raise TaskQueueEntryNotFound(run_id)
        return entry

    def _require_lease(
        self,
        run_id: UUID,
        lease_token: str,
        now: datetime,
    ) -> TaskQueueEntry:
        entry = self._require(run_id)
        reason = TaskLeaseRules.lost_reason(entry, lease_token=lease_token, now=now)
        if reason is not None:
            raise TaskLeaseLost(run_id, reason=reason)
        return entry

    def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry:
        if request.run_id in self._entries:
            raise TaskQueueConflict(
                f"task run {request.run_id} already has a queue entry",
                details={"run_id": str(request.run_id)},
            )
        entry = TaskQueueEntry(
            run_id=request.run_id,
            agent_id=request.agent_id,
            state=TaskQueueState.QUEUED,
            priority=request.priority,
            attempts=0,
            max_attempts=request.max_attempts,
            available_at=request.available_at or request.now,
            lease=None,
            last_error="",
            annotations=request.annotations,
            created_at=request.now,
            updated_at=request.now,
            finished_at=None,
        )
        self._entries[request.run_id] = entry
        return entry

    def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None:
        candidates = [
            entry
            for entry in self._entries.values()
            if entry.state is TaskQueueState.QUEUED
            and entry.available_at <= request.now
            and (request.agent_id is None or entry.agent_id == request.agent_id)
        ]
        if not candidates:
            return None
        candidates.sort(key=lambda entry: (-entry.priority, entry.available_at, entry.created_at))
        chosen = candidates[0]
        lease = TaskLease(
            worker_id=request.worker_id,
            token=TaskLeaseRules.mint_token(),
            claimed_at=request.now,
            expires_at=request.now + timedelta(seconds=request.lease_seconds),
        )
        updated = self.replace(
            chosen,
            state=TaskQueueState.CLAIMED,
            attempts=chosen.attempts + 1,
            lease=lease,
            updated_at=request.now,
        )
        self._entries[chosen.run_id] = updated
        return updated

    def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry:
        entry = self._require_lease(request.run_id, request.lease_token, request.now)
        assert entry.lease is not None  # _require_lease guarantees a live lease
        lease = TaskLease(
            worker_id=entry.lease.worker_id,
            token=entry.lease.token,
            claimed_at=entry.lease.claimed_at,
            expires_at=request.now + timedelta(seconds=request.lease_seconds),
        )
        updated = self.replace(entry, lease=lease, updated_at=request.now)
        self._entries[request.run_id] = updated
        return updated

    def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry:
        entry = self._require_lease(request.run_id, request.lease_token, request.now)
        updated = self.replace(
            entry,
            state=TaskQueueState.COMPLETED,
            lease=None,
            updated_at=request.now,
            finished_at=request.now,
        )
        self._entries[request.run_id] = updated
        return updated

    def fail(self, request: TaskFailRequest) -> TaskQueueEntry:
        entry = self._require_lease(request.run_id, request.lease_token, request.now)
        if request.retryable and entry.attempts < entry.max_attempts:
            updated = self.replace(
                entry,
                state=TaskQueueState.QUEUED,
                lease=None,
                last_error=request.error,
                available_at=TaskLeaseRules.availability(
                    entry, request.now, request.retry_delay_seconds
                ),
                updated_at=request.now,
            )
        else:
            updated = self.replace(
                entry,
                state=TaskQueueState.FAILED,
                lease=None,
                last_error=request.error,
                updated_at=request.now,
                finished_at=request.now,
            )
        self._entries[request.run_id] = updated
        return updated

    def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry:
        entry = self._require(request.run_id)
        if entry.state is TaskQueueState.CLAIMED:
            raise TaskQueueConflict(
                f"task run {request.run_id} is claimed; fail or cancel it with its lease",
                details={"run_id": str(request.run_id), "state": entry.state.value},
            )
        if entry.state is TaskQueueState.COMPLETED:
            raise TaskQueueConflict(
                f"task run {request.run_id} is already completed",
                details={"run_id": str(request.run_id), "state": entry.state.value},
            )
        updated = self.replace(
            entry,
            state=TaskQueueState.QUEUED,
            attempts=0,
            lease=None,
            last_error="",
            available_at=TaskLeaseRules.availability(entry, request.now, request.delay_seconds),
            updated_at=request.now,
            finished_at=None,
        )
        self._entries[request.run_id] = updated
        return updated

    def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry:
        entry = self._require(request.run_id)
        if entry.state.terminal:
            raise TaskQueueConflict(
                f"task run {request.run_id} is already {entry.state.value}",
                details={"run_id": str(request.run_id), "state": entry.state.value},
            )
        updated = self.replace(
            entry,
            state=TaskQueueState.CANCELLED,
            lease=None,
            last_error=request.reason,
            updated_at=request.now,
            finished_at=request.now,
        )
        self._entries[request.run_id] = updated
        return updated

    def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]:
        reclaimed: list[TaskQueueEntry] = []
        for entry in sorted(self._entries.values(), key=lambda item: item.updated_at):
            if len(reclaimed) >= request.limit:
                break
            if entry.state is not TaskQueueState.CLAIMED or entry.lease is None:
                continue
            if entry.lease.expires_at > request.now:
                continue
            if request.agent_id is not None and entry.agent_id != request.agent_id:
                continue
            if entry.attempts < entry.max_attempts:
                updated = self.replace(
                    entry,
                    state=TaskQueueState.QUEUED,
                    lease=None,
                    last_error=LEASE_EXPIRED_ERROR,
                    available_at=TaskLeaseRules.availability(
                        entry, request.now, request.retry_delay_seconds
                    ),
                    updated_at=request.now,
                )
            else:
                updated = self.replace(
                    entry,
                    state=TaskQueueState.FAILED,
                    lease=None,
                    last_error=LEASE_EXPIRED_ERROR,
                    updated_at=request.now,
                    finished_at=request.now,
                )
            self._entries[entry.run_id] = updated
            reclaimed.append(updated)
        return tuple(reclaimed)

    def get(self, run_id: UUID) -> TaskQueueEntry | None:
        return self._entries.get(run_id)

    def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]:
        selected = [
            entry
            for entry in self._entries.values()
            if (agent_id is None or entry.agent_id == agent_id)
            and (state is None or entry.state is state)
        ]
        selected.sort(key=lambda entry: (-entry.priority, entry.created_at, entry.run_id))
        return tuple(selected[: max(limit, 0)])

    def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats:
        scope = [
            entry
            for entry in self._entries.values()
            if agent_id is None or entry.agent_id == agent_id
        ]
        ready = 0
        active_leases = 0
        expired_leases = 0
        for entry in scope:
            if entry.state is TaskQueueState.QUEUED and entry.available_at <= now:
                ready += 1
            elif entry.state is TaskQueueState.CLAIMED and entry.lease is not None:
                if entry.lease.expires_at > now:
                    active_leases += 1
                else:
                    expired_leases += 1
        return TaskQueueStats(
            queued=sum(1 for item in scope if item.state is TaskQueueState.QUEUED),
            claimed=sum(1 for item in scope if item.state is TaskQueueState.CLAIMED),
            completed=sum(1 for item in scope if item.state is TaskQueueState.COMPLETED),
            failed=sum(1 for item in scope if item.state is TaskQueueState.FAILED),
            cancelled=sum(1 for item in scope if item.state is TaskQueueState.CANCELLED),
            ready=ready,
            active_leases=active_leases,
            expired_leases=expired_leases,
        )
