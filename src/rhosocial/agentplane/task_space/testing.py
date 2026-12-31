# src/rhosocial/agentplane/task_space/testing.py

"""Reference in-memory adapters for the task-space ports.

The sync and async adapters share the neutral ledgers from ``catalog`` and
``store``, so both tracks enforce exactly the same version lifecycle, revision
CAS, immutable binding and event sequencing rules. A database-backed adapter
implements the same rules transactionally; these are for applications' tests
and small single-process hosts.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from .catalog import TaskSpaceLedger
from .definitions import TaskSpaceStatus, TaskSpaceVersion
from .manager import (
    TaskCancelRequest,
    TaskClaimRequest,
    TaskCompleteRequest,
    TaskEnqueueRequest,
    TaskFailRequest,
    TaskHeartbeatRequest,
    TaskQueueEntry,
    TaskQueueState,
    TaskQueueStats,
    TaskReclaimRequest,
    TaskRequeueRequest,
)
from .queue import TaskQueueLedger
from .runs import (
    TaskEvent,
    TaskRun,
    TaskRunCommit,
    TaskRunOpen,
    TaskStepRecord,
)
from .store import TaskRunLedger


class InMemoryTaskSpaceCatalog:
    """Synchronous ``TaskSpaceCatalog`` backed by :class:`TaskSpaceLedger`."""

    def __init__(self) -> None:
        self._ledger = TaskSpaceLedger()

    def add(self, version: TaskSpaceVersion) -> TaskSpaceVersion:
        return self._ledger.add(version)

    def get(self, agent_id: str, version: int) -> TaskSpaceVersion | None:
        return self._ledger.get(agent_id, version)

    def active(self, agent_id: str) -> TaskSpaceVersion | None:
        return self._ledger.active(agent_id)

    def versions(self, agent_id: str) -> tuple[TaskSpaceVersion, ...]:
        return self._ledger.versions(agent_id)

    def transition(
        self,
        agent_id: str,
        version: int,
        target: TaskSpaceStatus,
        *,
        at: datetime,
    ) -> TaskSpaceVersion:
        return self._ledger.transition(agent_id, version, target, at=at)


class AsyncInMemoryTaskSpaceCatalog:
    """Asynchronous ``AsyncTaskSpaceCatalog`` backed by :class:`TaskSpaceLedger`.

    Each coroutine finishes its ledger call without yielding, so concurrent
    transitions cannot interleave inside one process.
    """

    def __init__(self) -> None:
        self._ledger = TaskSpaceLedger()

    async def add(self, version: TaskSpaceVersion) -> TaskSpaceVersion:
        return self._ledger.add(version)

    async def get(self, agent_id: str, version: int) -> TaskSpaceVersion | None:
        return self._ledger.get(agent_id, version)

    async def active(self, agent_id: str) -> TaskSpaceVersion | None:
        return self._ledger.active(agent_id)

    async def versions(self, agent_id: str) -> tuple[TaskSpaceVersion, ...]:
        return self._ledger.versions(agent_id)

    async def transition(
        self,
        agent_id: str,
        version: int,
        target: TaskSpaceStatus,
        *,
        at: datetime,
    ) -> TaskSpaceVersion:
        return self._ledger.transition(agent_id, version, target, at=at)


class InMemoryTaskRunStore:
    """Synchronous ``TaskRunStore`` backed by :class:`TaskRunLedger`."""

    def __init__(self) -> None:
        self._ledger = TaskRunLedger()

    def open(self, request: TaskRunOpen) -> TaskRun:
        return self._ledger.open(request)

    def get(self, run_id: UUID) -> TaskRun | None:
        return self._ledger.get(run_id)

    def commit(self, change: TaskRunCommit) -> TaskRun:
        return self._ledger.commit(change)

    def events_after(self, run_id: UUID, seq: int, *, limit: int) -> tuple[TaskEvent, ...]:
        return self._ledger.events_after(run_id, seq, limit=limit)

    def step_records(
        self, run_id: UUID, *, after_sequence: int = 0, limit: int = 100
    ) -> tuple[TaskStepRecord, ...]:
        return self._ledger.step_records(run_id, after_sequence=after_sequence, limit=limit)

    def expire_due(self, agent_id: str, now: datetime) -> tuple[TaskRun, ...]:
        return self._ledger.expire_due(agent_id, now)


class AsyncInMemoryTaskRunStore:
    """Asynchronous ``AsyncTaskRunStore`` backed by :class:`TaskRunLedger`.

    Each coroutine performs its check-and-mutate without yielding, so two
    concurrent commits at the same revision cannot both win in one process.
    """

    def __init__(self) -> None:
        self._ledger = TaskRunLedger()

    async def open(self, request: TaskRunOpen) -> TaskRun:
        return self._ledger.open(request)

    async def get(self, run_id: UUID) -> TaskRun | None:
        return self._ledger.get(run_id)

    async def commit(self, change: TaskRunCommit) -> TaskRun:
        return self._ledger.commit(change)

    async def events_after(self, run_id: UUID, seq: int, *, limit: int) -> tuple[TaskEvent, ...]:
        return self._ledger.events_after(run_id, seq, limit=limit)

    async def step_records(
        self, run_id: UUID, *, after_sequence: int = 0, limit: int = 100
    ) -> tuple[TaskStepRecord, ...]:
        return self._ledger.step_records(run_id, after_sequence=after_sequence, limit=limit)

    async def expire_due(self, agent_id: str, now: datetime) -> tuple[TaskRun, ...]:
        return self._ledger.expire_due(agent_id, now)


class InMemoryTaskManager:
    """Synchronous ``TaskManager`` backed by :class:`TaskQueueLedger`."""

    def __init__(self) -> None:
        self._ledger = TaskQueueLedger()

    def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry:
        return self._ledger.enqueue(request)

    def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None:
        return self._ledger.claim(request)

    def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry:
        return self._ledger.heartbeat(request)

    def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry:
        return self._ledger.complete(request)

    def fail(self, request: TaskFailRequest) -> TaskQueueEntry:
        return self._ledger.fail(request)

    def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry:
        return self._ledger.requeue(request)

    def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry:
        return self._ledger.cancel(request)

    def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]:
        return self._ledger.reclaim_expired(request)

    def get(self, run_id: UUID) -> TaskQueueEntry | None:
        return self._ledger.get(run_id)

    def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]:
        return self._ledger.entries(agent_id=agent_id, state=state, limit=limit)

    def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats:
        return self._ledger.stats(now=now, agent_id=agent_id)


class AsyncInMemoryTaskManager:
    """Asynchronous ``AsyncTaskManager`` backed by :class:`TaskQueueLedger`.

    Each coroutine performs its check-and-mutate without yielding, so two
    concurrent claims cannot both win the same entry in one process.
    """

    def __init__(self) -> None:
        self._ledger = TaskQueueLedger()

    async def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry:
        return self._ledger.enqueue(request)

    async def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None:
        return self._ledger.claim(request)

    async def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry:
        return self._ledger.heartbeat(request)

    async def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry:
        return self._ledger.complete(request)

    async def fail(self, request: TaskFailRequest) -> TaskQueueEntry:
        return self._ledger.fail(request)

    async def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry:
        return self._ledger.requeue(request)

    async def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry:
        return self._ledger.cancel(request)

    async def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]:
        return self._ledger.reclaim_expired(request)

    async def get(self, run_id: UUID) -> TaskQueueEntry | None:
        return self._ledger.get(run_id)

    async def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]:
        return self._ledger.entries(agent_id=agent_id, state=state, limit=limit)

    async def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats:
        return self._ledger.stats(now=now, agent_id=agent_id)
