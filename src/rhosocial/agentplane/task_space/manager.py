# src/rhosocial/agentplane/task_space/manager.py

"""Task manager contracts: queue entries, leases and the scheduling port.

A task manager schedules runs; it does not own run state. The run store keeps
the :class:`~rhosocial.agentplane.task_space.runs.TaskRun`, its events, step
records and permission snapshot. The manager keeps one queue entry per run:
priority, availability, retry budget, queue state and the active lease.

A queue entry also carries the application's own
:class:`~rhosocial.agentplane.task_space.annotations.TaskRunAnnotations`, so a
worker can read who and what a queued run belongs to without a second read
against the run store. Annotations are set at enqueue and never change: no
queue transition rewrites them.

Workers claim an entry, renew the lease while executing and then complete or
fail it. Every claim mints a fresh lease token, so a stale worker whose lease
was reclaimed can no longer heartbeat, complete or fail the entry: those calls
are refused with :class:`TaskLeaseLost`. Retries are bounded by
``max_attempts``; when the budget is exhausted the entry ends as ``failed``.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from enum import Enum
from secrets import token_hex
from typing import Protocol, runtime_checkable
from uuid import UUID

from pydantic import AwareDatetime, Field, StrictBool, StrictInt, field_validator, model_validator

from ..errors import NotFound, StateConflict
from .annotations import TaskRunAnnotations
from .base import TaskSpaceModel
from .definitions import AGENT_ID_PATTERN

#: The longest lease a single claim or heartbeat may hold.
MAX_LEASE_SECONDS = 24 * 60 * 60


class TaskQueueEntryNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """No queue entry exists for the run."""

    code = "task_queue_entry_not_found"

    def __init__(self, run_id: UUID) -> None:
        super().__init__(
            f"task run {run_id} has no task queue entry",
            details={"run_id": str(run_id)},
        )
        self.run_id = run_id


class TaskQueueConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The entry already exists or its state does not permit the move."""

    code = "task_queue_conflict"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message, details=details)


class TaskLeaseLost(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The caller no longer holds the entry's live lease."""

    code = "task_lease_lost"

    def __init__(self, run_id: UUID, *, reason: str, details: dict[str, object] | None = None):
        merged: dict[str, object] = {"run_id": str(run_id), "reason": reason}
        if details:
            merged.update(details)
        super().__init__(
            f"task run {run_id} lease is not held: {reason}",
            details=merged,
        )
        self.run_id = run_id
        self.reason = reason


class TaskQueueState(str, Enum):
    """Lifecycle of one queue entry."""

    QUEUED = "queued"
    CLAIMED = "claimed"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (
            TaskQueueState.COMPLETED,
            TaskQueueState.FAILED,
            TaskQueueState.CANCELLED,
        )


class TaskLease(TaskSpaceModel):
    """The right of one worker to execute one claimed entry until it expires."""

    worker_id: str = Field(min_length=1)
    token: str = Field(min_length=1)
    claimed_at: AwareDatetime
    expires_at: AwareDatetime

    @field_validator("worker_id", "token")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("lease fields must not be blank")
        return value

    @model_validator(mode="after")
    def _window_is_valid(self) -> TaskLease:
        if self.expires_at <= self.claimed_at:
            raise ValueError("lease expires_at must be later than claimed_at")
        return self


class TaskQueueEntry(TaskSpaceModel):
    """One run's scheduling state: priority, retry budget, lease and outcome.

    Higher ``priority`` values are served first. ``attempts`` counts claims
    already granted; a queued entry always has ``attempts < max_attempts``.
    ``annotations`` are the enqueueing application's own run fields, copied
    from the run and never interpreted here.
    """

    run_id: UUID
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    state: TaskQueueState
    priority: StrictInt = 0
    attempts: StrictInt = Field(default=0, ge=0)
    max_attempts: StrictInt = Field(default=3, ge=1)
    available_at: AwareDatetime
    lease: TaskLease | None = None
    last_error: str = ""
    annotations: TaskRunAnnotations = Field(default_factory=TaskRunAnnotations)
    created_at: AwareDatetime
    updated_at: AwareDatetime
    finished_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _entry_is_consistent(self) -> TaskQueueEntry:
        if self.attempts > self.max_attempts:
            raise ValueError("queue entry attempts must not exceed max_attempts")
        if self.available_at < self.created_at:
            raise ValueError("available_at must not precede created_at")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        if self.state is TaskQueueState.CLAIMED:
            if self.lease is None:
                raise ValueError("a claimed queue entry needs a lease")
            if self.lease.claimed_at > self.updated_at:
                raise ValueError("lease claimed_at must not follow updated_at")
        elif self.lease is not None:
            raise ValueError("only a claimed queue entry carries a lease")
        if self.state.terminal:
            if self.finished_at is None:
                raise ValueError("a terminal queue entry needs finished_at")
            if self.finished_at < self.updated_at:
                raise ValueError("finished_at must not precede updated_at")
        elif self.finished_at is not None:
            raise ValueError("a non-terminal queue entry has no finished_at")
        if self.state is TaskQueueState.FAILED and not self.last_error.strip():
            raise ValueError("a failed queue entry needs last_error")
        if self.state is TaskQueueState.QUEUED and self.attempts >= self.max_attempts:
            raise ValueError("a queued queue entry needs remaining attempts")
        return self

    @property
    def terminal(self) -> bool:
        return self.state.terminal


class TaskEnqueueRequest(TaskSpaceModel):
    """Register one run for scheduling; ``available_at`` defaults to ``now``.

    ``annotations`` are the run's own application fields, if the caller has
    them; a store copies them onto the entry and reads them back unchanged.
    """

    run_id: UUID
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    now: AwareDatetime
    priority: StrictInt = 0
    available_at: AwareDatetime | None = None
    max_attempts: StrictInt = Field(default=3, ge=1, le=100)
    annotations: TaskRunAnnotations = Field(default_factory=TaskRunAnnotations)

    @model_validator(mode="after")
    def _resolve_available_at(self) -> TaskEnqueueRequest:
        if self.available_at is None:
            object.__setattr__(self, "available_at", self.now)
        elif self.available_at < self.now:
            raise ValueError("available_at must not precede now")
        return self


class TaskClaimRequest(TaskSpaceModel):
    """Ask for the next ready entry, optionally narrowed to one agent."""

    worker_id: str = Field(min_length=1)
    now: AwareDatetime
    lease_seconds: StrictInt = Field(default=60, gt=0, le=MAX_LEASE_SECONDS)
    agent_id: str | None = Field(default=None, pattern=AGENT_ID_PATTERN)

    @field_validator("worker_id")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("claim worker_id must not be blank")
        return value


class TaskHeartbeatRequest(TaskSpaceModel):
    """Extend the live lease held by one worker."""

    run_id: UUID
    lease_token: str = Field(min_length=1)
    now: AwareDatetime
    lease_seconds: StrictInt = Field(default=60, gt=0, le=MAX_LEASE_SECONDS)

    @field_validator("lease_token")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("lease_token must not be blank")
        return value


class TaskCompleteRequest(TaskSpaceModel):
    """Release a live lease as completed."""

    run_id: UUID
    lease_token: str = Field(min_length=1)
    now: AwareDatetime

    @field_validator("lease_token")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("lease_token must not be blank")
        return value


class TaskFailRequest(TaskSpaceModel):
    """Release a live lease as failed, or re-queue it while attempts remain."""

    run_id: UUID
    lease_token: str = Field(min_length=1)
    now: AwareDatetime
    error: str = Field(min_length=1)
    retryable: StrictBool = True
    retry_delay_seconds: StrictInt = Field(default=0, ge=0)

    @field_validator("lease_token", "error")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("failure fields must not be blank")
        return value


class TaskRequeueRequest(TaskSpaceModel):
    """Re-arm a non-completed entry: reset attempts and clear the old error."""

    run_id: UUID
    now: AwareDatetime
    delay_seconds: StrictInt = Field(default=0, ge=0)


class TaskCancelRequest(TaskSpaceModel):
    """Stop a non-terminal entry; ``reason`` is kept as ``last_error``."""

    run_id: UUID
    now: AwareDatetime
    reason: str = ""


class TaskReclaimRequest(TaskSpaceModel):
    """Reclaim entries whose lease has expired at ``now``."""

    now: AwareDatetime
    agent_id: str | None = Field(default=None, pattern=AGENT_ID_PATTERN)
    limit: StrictInt = Field(default=100, gt=0, le=1000)
    retry_delay_seconds: StrictInt = Field(default=0, ge=0)


class TaskQueueStats(TaskSpaceModel):
    """Counts of queue entries by state at one instant."""

    queued: StrictInt = Field(default=0, ge=0)
    claimed: StrictInt = Field(default=0, ge=0)
    completed: StrictInt = Field(default=0, ge=0)
    failed: StrictInt = Field(default=0, ge=0)
    cancelled: StrictInt = Field(default=0, ge=0)
    ready: StrictInt = Field(default=0, ge=0)
    active_leases: StrictInt = Field(default=0, ge=0)
    expired_leases: StrictInt = Field(default=0, ge=0)

    @property
    def total(self) -> int:
        return self.queued + self.claimed + self.completed + self.failed + self.cancelled

    def count_for(self, state: TaskQueueState) -> int:
        return {
            TaskQueueState.QUEUED: self.queued,
            TaskQueueState.CLAIMED: self.claimed,
            TaskQueueState.COMPLETED: self.completed,
            TaskQueueState.FAILED: self.failed,
            TaskQueueState.CANCELLED: self.cancelled,
        }[state]


class TaskLeaseRules:
    """The scheduling rules every task manager enforces, as pure functions.

    The in-memory adapter, a database adapter's compare-and-set statements and
    a test that asserts one of them all read the same definitions from here, so
    "which lease is live" and "when is an entry ready" cannot drift between
    implementations.
    """

    #: The ``last_error`` recorded when a lease outlived its worker.
    EXPIRED_ERROR = "lease expired"

    @staticmethod
    def mint_token() -> str:
        """A fresh opaque lease token (32 hex characters)."""
        return token_hex(16)

    @staticmethod
    def availability(entry: TaskQueueEntry, now: datetime, delay_seconds: int) -> datetime:
        """When a re-queued entry becomes claimable, never before it was created."""
        moment = now + timedelta(seconds=delay_seconds)
        return moment if moment >= entry.created_at else entry.created_at

    @staticmethod
    def lost_reason(
        entry: TaskQueueEntry,
        *,
        lease_token: str,
        now: datetime,
    ) -> str | None:
        """Why the caller does not hold the entry's live lease (``None`` if it does)."""
        if entry.state is not TaskQueueState.CLAIMED or entry.lease is None:
            return f"entry is {entry.state.value}, not claimed"
        if entry.lease.token != lease_token:
            return "lease token does not match"
        if now >= entry.lease.expires_at:
            return "lease has expired"
        return None


@runtime_checkable
class TaskManager(Protocol):
    """Synchronous scheduling port for task runs.

    Implementations keep one entry per run, enforce a unique run id, grant
    each claim exclusively with a fenced lease token, honour ``available_at``
    when claiming, and bound retries with ``max_attempts``. They never mutate
    run state, events or step records: the run store stays the authority for
    those.
    """

    def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry: ...

    def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None: ...

    def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry: ...

    def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry: ...

    def fail(self, request: TaskFailRequest) -> TaskQueueEntry: ...

    def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry: ...

    def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry: ...

    def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]: ...

    def get(self, run_id: UUID) -> TaskQueueEntry | None: ...

    def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]: ...

    def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats: ...


@runtime_checkable
class AsyncTaskManager(Protocol):
    """Asynchronous scheduling port; same methods as :class:`TaskManager`."""

    async def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry: ...

    async def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None: ...

    async def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry: ...

    async def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry: ...

    async def fail(self, request: TaskFailRequest) -> TaskQueueEntry: ...

    async def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry: ...

    async def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry: ...

    async def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]: ...

    async def get(self, run_id: UUID) -> TaskQueueEntry | None: ...

    async def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]: ...

    async def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats: ...
