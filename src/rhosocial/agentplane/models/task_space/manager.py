# src/rhosocial/agentplane/task_space_storage/manager.py

"""A database-backed task manager: the same rules, one row per run.

The queue is a table, not a process. A claim is a compare-and-set update that
only succeeds while the row is still ``queued`` and its attempt count is the
one the claimer read; heartbeat, completion and failure are compare-and-set
updates guarded by the lease token *and* the live lease window, so two workers
can never own one attempt.

Nothing here writes SQL. Conditions are ActiveRecord expression trees over the
record's columns and assignments are plain values, run through the model's
typed ``update_all``; the backend renders the statement for whichever dialect
is in use. Every rule the manager enforces comes from
:class:`~rhosocial.agentplane.task_space.manager.TaskLeaseRules`, the same
definitions the in-memory adapter uses, so the two cannot drift apart.

The synchronous and asynchronous managers are twins with identical method
names; the condition/assignment builders and the row mapping are shared classes.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from uuid import UUID

from ...errors import StorageUnavailable
from ...task_space.annotations import TaskRunAnnotations
from ...task_space.manager import (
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
from .module import AsyncTaskQueueStorageModule, TaskQueueStorageModule
from .records import AsyncTaskRunQueueRecord, QueueTimes, TaskRunQueueRecord

#: The typed refusals this module raises; they pass through untouched.
PORT_ERRORS = (TaskQueueEntryNotFound, TaskLeaseLost, TaskQueueConflict)


class QueueUpdates:
    """The typed conditions and assignment sets every compare-and-set needs.

    A condition is an expression over the record's columns and a value set is a
    plain dict; together they become one ``UPDATE`` through the model's own
    ``update_all``, so no statement text is written here.
    """

    @staticmethod
    def constrain(query: Any, conditions: list[Any]) -> Any:
        """Apply every condition to one query; ``where`` takes one at a time."""
        for condition in conditions:
            query = query.where(condition)
        return query

    @staticmethod
    def live(model: Any, *, run_id: str, lease_token: str, now: datetime) -> list[Any]:
        """Conditions of a lease the caller still holds at ``now``."""
        return [
            model.c.run_id == run_id,
            model.c.state == TaskQueueState.CLAIMED.value,
            model.c.lease_token == lease_token,
            model.c.lease_until > now,
        ]

    @staticmethod
    def held(model: Any, *, run_id: str, lease_token: str) -> list[Any]:
        """Conditions of a lease the caller holds, without a window check.

        Used where the window has already been verified (a failure) or is by
        definition past (a reclamation); the token still fences the row so a
        worker that lost it can never overwrite another's state.
        """
        return [
            model.c.run_id == run_id,
            model.c.state == TaskQueueState.CLAIMED.value,
            model.c.lease_token == lease_token,
        ]

    @staticmethod
    def claim(model: Any, *, row_id: int, attempts: int) -> list[Any]:
        """Conditions of the exact queued row and attempt count the claimer read."""
        return [
            model.c.id == row_id,
            model.c.state == TaskQueueState.QUEUED.value,
            model.c.attempts == attempts,
        ]

    @staticmethod
    def claim_values(
        *,
        attempts: int,
        worker_id: str,
        lease_token: str,
        claimed_at: datetime,
        lease_until: datetime,
        now: datetime,
    ) -> dict[str, Any]:
        """The state a claim leaves behind."""
        return {
            "state": TaskQueueState.CLAIMED.value,
            "attempts": attempts + 1,
            "worker_id": worker_id,
            "lease_token": lease_token,
            "claimed_at": claimed_at,
            "lease_until": lease_until,
            "updated_at": now,
        }

    @staticmethod
    def heartbeat_values(*, lease_until: datetime, now: datetime) -> dict[str, Any]:
        """The lease window a heartbeat sets."""
        return {"lease_until": lease_until, "updated_at": now}

    @staticmethod
    def released(
        *, state: TaskQueueState, now: datetime, last_error: str | None = None
    ) -> dict[str, Any]:
        """The row a terminal transition leaves behind: no worker, no lease."""
        values: dict[str, Any] = {
            "state": state.value,
            "worker_id": "",
            "lease_token": "",
            "claimed_at": None,
            "lease_until": None,
            "updated_at": now,
            "finished_at": now,
        }
        if last_error is not None:
            values["last_error"] = last_error
        return values

    @staticmethod
    def requeued(
        *,
        attempts: int,
        last_error: str,
        available_at: datetime,
        now: datetime,
    ) -> dict[str, Any]:
        """The row a retry or a requeue leaves behind: queued, no lease."""
        return {
            "state": TaskQueueState.QUEUED.value,
            "attempts": attempts,
            "last_error": last_error,
            "available_at": available_at,
            "worker_id": "",
            "lease_token": "",
            "claimed_at": None,
            "lease_until": None,
            "updated_at": now,
            "finished_at": None,
        }

    @staticmethod
    def candidates(model: Any, *, now: datetime, agent_id: str | None) -> Any:
        """The query for the one entry a claim should try first.

        Priority first, then the longest-waiting: a higher priority that is not
        available yet must not block a ready one.
        """
        query = model.query().where(model.c.state == TaskQueueState.QUEUED.value)
        query = query.where(model.c.available_at <= now)
        if agent_id is not None:
            query = query.where(model.c.agent_id == agent_id)
        return query.order_by(
            (model.c.priority, "DESC"),
            model.c.available_at,
            model.c.created_at,
        ).limit(1)

    @staticmethod
    def expired(
        model: Any,
        *,
        now: datetime,
        agent_id: str | None = None,
        limit: int,
    ) -> Any:
        """The query of claimed entries whose lease passed at ``now``."""
        query: Any = model.query().where(model.c.state == TaskQueueState.CLAIMED.value)
        query = query.where(model.c.lease_until <= now)
        if agent_id is not None:
            query = query.where(model.c.agent_id == agent_id)
        return query.order_by(model.c.lease_until).limit(limit)


class QueueRows:
    """Map a queue request onto a record's columns and a record onto the contract."""

    #: Attempts granted before a run is given up on when the caller says nothing.
    DEFAULT_MAX_ATTEMPTS = 3

    @staticmethod
    def run_key(run_id: UUID) -> str:
        """The text form a row stores; ``UUID`` has no column type here."""
        return str(run_id)

    @staticmethod
    def parse_run_key(value: str) -> UUID:
        return UUID(value)

    @classmethod
    def enqueue_fields(cls, request: TaskEnqueueRequest) -> dict[str, Any]:
        """The columns of a freshly queued row."""
        moment = QueueTimes.stored(request.now)
        available = request.available_at if request.available_at is not None else request.now
        return {
            "run_id": cls.run_key(request.run_id),
            "agent_id": request.agent_id,
            "state": TaskQueueState.QUEUED.value,
            "priority": request.priority,
            "attempts": 0,
            "max_attempts": request.max_attempts,
            "available_at": QueueTimes.stored(available),
            "worker_id": "",
            "lease_token": "",
            "claimed_at": None,
            "lease_until": None,
            "last_error": "",
            "annotations": request.annotations.as_text(),
            "created_at": moment,
            "updated_at": moment,
            "finished_at": None,
        }

    @classmethod
    def entry(cls, record: Any) -> TaskQueueEntry:
        """The typed contract view of one row."""
        token = str(record.lease_token or "")
        worker = str(record.worker_id or "")
        claimed_at = QueueTimes.parsed(record.claimed_at)
        lease_until = QueueTimes.parsed(record.lease_until)
        lease: TaskLease | None = None
        if token and worker and claimed_at is not None and lease_until is not None:
            lease = TaskLease(
                worker_id=worker,
                token=token,
                claimed_at=claimed_at,
                expires_at=lease_until,
            )
        created_at = QueueTimes.parsed(record.created_at)
        if created_at is None:
            raise StorageUnavailable(
                "queue row has no created_at",
                details={"row_id": int(record.id or 0)},
            )
        available_at = QueueTimes.parsed(record.available_at) or created_at
        updated_at = QueueTimes.parsed(record.updated_at) or created_at
        return TaskQueueEntry(
            run_id=cls.parse_run_key(str(record.run_id)),
            agent_id=str(record.agent_id),
            state=TaskQueueState(str(record.state)),
            priority=int(record.priority),
            attempts=int(record.attempts),
            max_attempts=int(record.max_attempts),
            available_at=available_at,
            lease=lease,
            last_error=str(record.last_error or ""),
            annotations=cls.annotations(record),
            created_at=created_at,
            updated_at=updated_at,
            finished_at=QueueTimes.parsed(record.finished_at),
        )

    @staticmethod
    def annotations(record: Any) -> TaskRunAnnotations:
        """The entry's application fields, read from their stored JSON text.

        A row written before the column existed (or by a deployment that never
        filled it) holds the empty string; that reads as the empty container.
        """
        return TaskRunAnnotations.from_text(str(record.annotations or ""))

    @classmethod
    def lease_end(cls, now: datetime, lease_seconds: int) -> datetime:
        """The instant a lease granted at ``now`` expires, in the column convention."""
        return QueueTimes.stored(now + timedelta(seconds=lease_seconds))


class DatabaseTaskManager:
    """``TaskManager`` over one synchronous storage module."""

    #: How many claim races one call absorbs before giving up.
    CLAIM_ATTEMPTS = 5

    def __init__(self, storage: TaskQueueStorageModule) -> None:
        self._storage = storage

    @property
    def storage(self) -> TaskQueueStorageModule:
        return self._storage

    # ---- queue --------------------------------------------------------------

    def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry:
        """Register one run; a second entry for the same run is refused."""
        fields = QueueRows.enqueue_fields(request)
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                with model.transaction():
                    existing = model.query().where(model.c.run_id == fields["run_id"]).one()
                    if existing is not None:
                        raise TaskQueueConflict(
                            f"task run {request.run_id} already has a queue entry",
                            details={"run_id": str(request.run_id)},
                        )
                    record = model(**fields)
                    record.save()
                    return QueueRows.entry(record)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001 - the port answers with typed errors
            raise self._unavailable(exc) from exc

    def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None:
        """Take the best ready entry and lease it to this worker.

        The pick is a plain read; exclusivity comes from the compare-and-set
        update that follows it, which only succeeds while the row is still
        queued with the attempt count the picker read. A lost race simply
        re-reads the queue, so no row lock (and no dialect capability question)
        is involved.
        """
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                for _attempt in range(self.CLAIM_ATTEMPTS):
                    with model.transaction():
                        candidate = QueueUpdates.candidates(
                            model, now=now, agent_id=request.agent_id
                        ).one()
                        if candidate is None:
                            return None
                        attempts = int(candidate.attempts)
                        affected = QueueUpdates.constrain(
                            model.query(),
                            QueueUpdates.claim(
                                model, row_id=int(candidate.id or 0), attempts=attempts
                            ),
                        ).update_all(
                            QueueUpdates.claim_values(
                                attempts=attempts,
                                worker_id=request.worker_id,
                                lease_token=TaskLeaseRules.mint_token(),
                                claimed_at=now,
                                lease_until=QueueRows.lease_end(request.now, request.lease_seconds),
                                now=now,
                            )
                        )
                        if affected == 1:
                            record: Any = (
                                model.query().where(model.c.id == int(candidate.id or 0)).one()
                            )
                            return None if record is None else QueueRows.entry(record)
                return None
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry:
        """Extend the live lease held by this worker."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        key = QueueRows.run_key(request.run_id)
        try:
            with self._storage.connection():
                affected = QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.live(model, run_id=key, lease_token=request.lease_token, now=now),
                ).update_all(
                    QueueUpdates.heartbeat_values(
                        lease_until=QueueRows.lease_end(request.now, request.lease_seconds),
                        now=now,
                    )
                )
                if affected != 1:
                    raise self._lost(request.run_id, request.lease_token, now)
                return self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry:
        """Release a live lease as completed."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        key = QueueRows.run_key(request.run_id)
        try:
            with self._storage.connection():
                affected = QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.live(model, run_id=key, lease_token=request.lease_token, now=now),
                ).update_all(QueueUpdates.released(state=TaskQueueState.COMPLETED, now=now))
                if affected != 1:
                    raise self._lost(request.run_id, request.lease_token, now)
                return self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def fail(self, request: TaskFailRequest) -> TaskQueueEntry:
        """Release a live lease as failed, or re-queue it while attempts remain."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                entry = self._entry(model, request.run_id, now, request.lease_token)
                if request.retryable and entry.attempts < entry.max_attempts:
                    available_at = TaskLeaseRules.availability(
                        entry, request.now, request.retry_delay_seconds
                    )
                    values = QueueUpdates.requeued(
                        attempts=entry.attempts,
                        last_error=request.error,
                        available_at=QueueTimes.stored(available_at),
                        now=now,
                    )
                else:
                    values = QueueUpdates.released(
                        state=TaskQueueState.FAILED, now=now, last_error=request.error
                    )
                affected = QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.held(
                        model,
                        run_id=QueueRows.run_key(request.run_id),
                        lease_token=request.lease_token,
                    ),
                ).update_all(values)
                if affected != 1:
                    raise self._lost(request.run_id, request.lease_token, now)
                return self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry:
        """Re-arm a non-completed entry: reset attempts and clear the old error."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                entry = self._entry(model, request.run_id, now, None)
                if entry.state in (TaskQueueState.CLAIMED, TaskQueueState.COMPLETED):
                    raise TaskQueueConflict(
                        f"task run {request.run_id} is {entry.state.value}; requeue cannot "
                        "take it back",
                        details={"run_id": str(request.run_id), "state": entry.state.value},
                    )
                available_at = TaskLeaseRules.availability(
                    entry, request.now, request.delay_seconds
                )
                affected = QueueUpdates.constrain(
                    model.query(),
                    [
                        model.c.run_id == QueueRows.run_key(request.run_id),
                        model.c.state == entry.state.value,
                    ],
                ).update_all(
                    QueueUpdates.requeued(
                        attempts=0,
                        last_error="",
                        available_at=QueueTimes.stored(available_at),
                        now=now,
                    )
                )
                if affected != 1:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} moved while it was being requeued",
                        details={"run_id": str(request.run_id)},
                    )
                return self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry:
        """Stop a non-terminal entry; ``reason`` is kept as ``last_error``."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                entry = self._entry(model, request.run_id, now, None)
                if entry.terminal:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} is already {entry.state.value}",
                        details={"run_id": str(request.run_id), "state": entry.state.value},
                    )
                affected = QueueUpdates.constrain(
                    model.query(),
                    [
                        model.c.run_id == QueueRows.run_key(request.run_id),
                        model.c.state == entry.state.value,
                    ],
                ).update_all(
                    QueueUpdates.released(
                        state=TaskQueueState.CANCELLED, now=now, last_error=request.reason
                    )
                )
                if affected != 1:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} moved while it was being cancelled",
                        details={"run_id": str(request.run_id)},
                    )
                return self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]:
        """Re-queue or fail every entry whose lease expired at ``now``."""
        now = QueueTimes.stored(request.now)
        model: Any = TaskRunQueueRecord
        reclaimed: list[TaskQueueEntry] = []
        try:
            with self._storage.connection():
                with model.transaction():
                    query: Any = QueueUpdates.expired(
                        model, now=now, agent_id=request.agent_id, limit=request.limit
                    )
                    for candidate in query.all():
                        entry = QueueRows.entry(candidate)
                        if entry.attempts < entry.max_attempts:
                            available_at = TaskLeaseRules.availability(
                                entry, request.now, request.retry_delay_seconds
                            )
                            values = QueueUpdates.requeued(
                                attempts=entry.attempts,
                                last_error=TaskLeaseRules.EXPIRED_ERROR,
                                available_at=QueueTimes.stored(available_at),
                                now=now,
                            )
                        else:
                            values = QueueUpdates.released(
                                state=TaskQueueState.FAILED,
                                now=now,
                                last_error=TaskLeaseRules.EXPIRED_ERROR,
                            )
                        affected = QueueUpdates.constrain(
                            model.query(),
                            QueueUpdates.held(
                                model,
                                run_id=str(candidate.run_id),
                                lease_token=str(candidate.lease_token or ""),
                            ),
                        ).update_all(values)
                        if affected == 1:
                            reclaimed.append(self._reload(entry.run_id))
                    return tuple(reclaimed)
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    # ---- lookup -------------------------------------------------------------

    def get(self, run_id: UUID) -> TaskQueueEntry | None:
        """One entry by run id, without moving it."""
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                record: Any = model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
                return None if record is None else QueueRows.entry(record)
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]:
        """Entries in the given state, highest priority and oldest first."""
        model: Any = TaskRunQueueRecord
        try:
            with self._storage.connection():
                query: Any = model.query()
                if agent_id is not None:
                    query = query.where(model.c.agent_id == agent_id)
                if state is not None:
                    query = query.where(model.c.state == state.value)
                query = query.order_by(
                    (model.c.priority, "DESC"), model.c.created_at, model.c.run_id
                ).limit(max(limit, 0))
                return tuple(QueueRows.entry(row) for row in query.all())
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats:
        """Counts of queue entries by state at one instant."""
        model: Any = TaskRunQueueRecord
        moment = QueueTimes.stored(now)
        try:
            with self._storage.connection():
                counts: dict[TaskQueueState, int] = {}
                for state in TaskQueueState:
                    query: Any = model.query()
                    if agent_id is not None:
                        query = query.where(model.c.agent_id == agent_id)
                    counts[state] = int(query.where(model.c.state == state.value).count())
                ready: Any = model.query()
                if agent_id is not None:
                    ready = ready.where(model.c.agent_id == agent_id)
                ready = ready.where(model.c.state == TaskQueueState.QUEUED.value)
                ready = ready.where(model.c.available_at <= moment)
                active: Any = model.query()
                if agent_id is not None:
                    active = active.where(model.c.agent_id == agent_id)
                active = active.where(model.c.state == TaskQueueState.CLAIMED.value)
                active = active.where(model.c.lease_until > moment)
                expired: Any = model.query()
                if agent_id is not None:
                    expired = expired.where(model.c.agent_id == agent_id)
                expired = expired.where(model.c.state == TaskQueueState.CLAIMED.value)
                expired = expired.where(model.c.lease_until <= moment)
                return TaskQueueStats(
                    queued=counts[TaskQueueState.QUEUED],
                    claimed=counts[TaskQueueState.CLAIMED],
                    completed=counts[TaskQueueState.COMPLETED],
                    failed=counts[TaskQueueState.FAILED],
                    cancelled=counts[TaskQueueState.CANCELLED],
                    ready=int(ready.count()),
                    active_leases=int(active.count()),
                    expired_leases=int(expired.count()),
                )
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    # ---- internals ----------------------------------------------------------

    @staticmethod
    def _unavailable(exc: BaseException) -> StorageUnavailable:
        """One normalized diagnosis for a failed queue operation."""
        return StorageUnavailable(
            "task queue storage is unavailable",
            details={"error": type(exc).__name__},
        )

    @staticmethod
    def _entry(
        model: Any,
        run_id: UUID,
        now: datetime,
        lease_token: str | None,
    ) -> TaskQueueEntry:
        """The row's typed view, after checking the caller still holds its lease."""
        record: Any = model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        entry = QueueRows.entry(record)
        if lease_token is not None:
            moment = QueueTimes.parsed(now)
            if moment is None:
                raise StorageUnavailable("a queue transition needs an instant")
            reason = TaskLeaseRules.lost_reason(entry, lease_token=lease_token, now=moment)
            if reason is not None:
                raise TaskLeaseLost(run_id, reason=reason)
        return entry

    def _lost(self, run_id: UUID, lease_token: str, now: datetime) -> TaskLeaseLost:
        """Why a compare-and-set for a lease was refused."""
        model: Any = TaskRunQueueRecord
        record: Any = model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        moment = QueueTimes.parsed(now)
        if moment is None:
            raise StorageUnavailable("a queue transition needs an instant")
        reason = TaskLeaseRules.lost_reason(
            QueueRows.entry(record), lease_token=lease_token, now=moment
        )
        return TaskLeaseLost(run_id, reason=reason or "lease is no longer held")

    @staticmethod
    def _reload(run_id: UUID) -> TaskQueueEntry:
        """The current row of one run after a successful transition."""
        model: Any = TaskRunQueueRecord
        record: Any = model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        return QueueRows.entry(record)


class AsyncDatabaseTaskManager:
    """``AsyncTaskManager`` over one asynchronous storage module.

    Every coroutine performs its check-and-mutate inside one transaction where
    two statements are involved, so a compare-and-set that loses the race
    changes nothing and the caller learns the row moved rather than the wrong
    worker's state being overwritten.
    """

    #: How many claim races one call absorbs before giving up.
    CLAIM_ATTEMPTS = DatabaseTaskManager.CLAIM_ATTEMPTS

    def __init__(self, storage: AsyncTaskQueueStorageModule) -> None:
        self._storage = storage

    @property
    def storage(self) -> AsyncTaskQueueStorageModule:
        return self._storage

    # ---- queue --------------------------------------------------------------

    async def enqueue(self, request: TaskEnqueueRequest) -> TaskQueueEntry:
        """Register one run; a second entry for the same run is refused."""
        fields = QueueRows.enqueue_fields(request)
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                async with model.transaction():
                    existing = await model.query().where(model.c.run_id == fields["run_id"]).one()
                    if existing is not None:
                        raise TaskQueueConflict(
                            f"task run {request.run_id} already has a queue entry",
                            details={"run_id": str(request.run_id)},
                        )
                    record = model(**fields)
                    await record.save()
                    return QueueRows.entry(record)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001 - the port answers with typed errors
            raise self._unavailable(exc) from exc

    async def claim(self, request: TaskClaimRequest) -> TaskQueueEntry | None:
        """Take the best ready entry and lease it to this worker.

        The pick is a plain read; exclusivity comes from the compare-and-set
        update that follows it, which only succeeds while the row is still
        queued with the attempt count the picker read. A lost race re-reads the
        queue, so no row lock (and no dialect capability question) is involved.
        """
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                for _attempt in range(self.CLAIM_ATTEMPTS):
                    async with model.transaction():
                        candidate = await QueueUpdates.candidates(
                            model, now=now, agent_id=request.agent_id
                        ).one()
                        if candidate is None:
                            return None
                        attempts = int(candidate.attempts)
                        affected = await QueueUpdates.constrain(
                            model.query(),
                            QueueUpdates.claim(
                                model, row_id=int(candidate.id or 0), attempts=attempts
                            ),
                        ).update_all(
                            QueueUpdates.claim_values(
                                attempts=attempts,
                                worker_id=request.worker_id,
                                lease_token=TaskLeaseRules.mint_token(),
                                claimed_at=now,
                                lease_until=QueueRows.lease_end(request.now, request.lease_seconds),
                                now=now,
                            )
                        )
                        if affected == 1:
                            record: Any = (
                                await model.query()
                                .where(model.c.id == int(candidate.id or 0))
                                .one()
                            )
                            return None if record is None else QueueRows.entry(record)
                return None
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def heartbeat(self, request: TaskHeartbeatRequest) -> TaskQueueEntry:
        """Extend the live lease held by this worker."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        key = QueueRows.run_key(request.run_id)
        try:
            async with self._storage.connection():
                affected = await QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.live(model, run_id=key, lease_token=request.lease_token, now=now),
                ).update_all(
                    QueueUpdates.heartbeat_values(
                        lease_until=QueueRows.lease_end(request.now, request.lease_seconds),
                        now=now,
                    )
                )
                if affected != 1:
                    raise await self._lost(request.run_id, request.lease_token, now)
                return await self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def complete(self, request: TaskCompleteRequest) -> TaskQueueEntry:
        """Release a live lease as completed."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        key = QueueRows.run_key(request.run_id)
        try:
            async with self._storage.connection():
                affected = await QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.live(model, run_id=key, lease_token=request.lease_token, now=now),
                ).update_all(QueueUpdates.released(state=TaskQueueState.COMPLETED, now=now))
                if affected != 1:
                    raise await self._lost(request.run_id, request.lease_token, now)
                return await self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def fail(self, request: TaskFailRequest) -> TaskQueueEntry:
        """Release a live lease as failed, or re-queue it while attempts remain."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                entry = await self._entry(model, request.run_id, now, request.lease_token)
                if request.retryable and entry.attempts < entry.max_attempts:
                    available_at = TaskLeaseRules.availability(
                        entry, request.now, request.retry_delay_seconds
                    )
                    values = QueueUpdates.requeued(
                        attempts=entry.attempts,
                        last_error=request.error,
                        available_at=QueueTimes.stored(available_at),
                        now=now,
                    )
                else:
                    values = QueueUpdates.released(
                        state=TaskQueueState.FAILED, now=now, last_error=request.error
                    )
                affected = await QueueUpdates.constrain(
                    model.query(),
                    QueueUpdates.held(
                        model,
                        run_id=QueueRows.run_key(request.run_id),
                        lease_token=request.lease_token,
                    ),
                ).update_all(values)
                if affected != 1:
                    raise await self._lost(request.run_id, request.lease_token, now)
                return await self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def requeue(self, request: TaskRequeueRequest) -> TaskQueueEntry:
        """Re-arm a non-completed entry: reset attempts and clear the old error."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                entry = await self._entry(model, request.run_id, now, None)
                if entry.state in (TaskQueueState.CLAIMED, TaskQueueState.COMPLETED):
                    raise TaskQueueConflict(
                        f"task run {request.run_id} is {entry.state.value}; requeue cannot "
                        "take it back",
                        details={"run_id": str(request.run_id), "state": entry.state.value},
                    )
                available_at = TaskLeaseRules.availability(
                    entry, request.now, request.delay_seconds
                )
                affected = await QueueUpdates.constrain(
                    model.query(),
                    [
                        model.c.run_id == QueueRows.run_key(request.run_id),
                        model.c.state == entry.state.value,
                    ],
                ).update_all(
                    QueueUpdates.requeued(
                        attempts=0,
                        last_error="",
                        available_at=QueueTimes.stored(available_at),
                        now=now,
                    )
                )
                if affected != 1:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} moved while it was being requeued",
                        details={"run_id": str(request.run_id)},
                    )
                return await self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def cancel(self, request: TaskCancelRequest) -> TaskQueueEntry:
        """Stop a non-terminal entry; ``reason`` is kept as ``last_error``."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                entry = await self._entry(model, request.run_id, now, None)
                if entry.terminal:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} is already {entry.state.value}",
                        details={"run_id": str(request.run_id), "state": entry.state.value},
                    )
                affected = await QueueUpdates.constrain(
                    model.query(),
                    [
                        model.c.run_id == QueueRows.run_key(request.run_id),
                        model.c.state == entry.state.value,
                    ],
                ).update_all(
                    QueueUpdates.released(
                        state=TaskQueueState.CANCELLED, now=now, last_error=request.reason
                    )
                )
                if affected != 1:
                    raise TaskQueueConflict(
                        f"task run {request.run_id} moved while it was being cancelled",
                        details={"run_id": str(request.run_id)},
                    )
                return await self._reload(request.run_id)
        except PORT_ERRORS:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def reclaim_expired(self, request: TaskReclaimRequest) -> tuple[TaskQueueEntry, ...]:
        """Re-queue or fail every entry whose lease expired at ``now``."""
        now = QueueTimes.stored(request.now)
        model: Any = AsyncTaskRunQueueRecord
        reclaimed: list[TaskQueueEntry] = []
        try:
            async with self._storage.connection():
                async with model.transaction():
                    query: Any = QueueUpdates.expired(
                        model, now=now, agent_id=request.agent_id, limit=request.limit
                    )
                    for candidate in await query.all():
                        entry = QueueRows.entry(candidate)
                        if entry.attempts < entry.max_attempts:
                            available_at = TaskLeaseRules.availability(
                                entry, request.now, request.retry_delay_seconds
                            )
                            values = QueueUpdates.requeued(
                                attempts=entry.attempts,
                                last_error=TaskLeaseRules.EXPIRED_ERROR,
                                available_at=QueueTimes.stored(available_at),
                                now=now,
                            )
                        else:
                            values = QueueUpdates.released(
                                state=TaskQueueState.FAILED,
                                now=now,
                                last_error=TaskLeaseRules.EXPIRED_ERROR,
                            )
                        affected = await QueueUpdates.constrain(
                            model.query(),
                            QueueUpdates.held(
                                model,
                                run_id=str(candidate.run_id),
                                lease_token=str(candidate.lease_token or ""),
                            ),
                        ).update_all(values)
                        if affected == 1:
                            reclaimed.append(await self._reload(entry.run_id))
                    return tuple(reclaimed)
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    # ---- lookup -------------------------------------------------------------

    async def get(self, run_id: UUID) -> TaskQueueEntry | None:
        """One entry by run id, without moving it."""
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                record = (
                    await model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
                )
                return None if record is None else QueueRows.entry(record)
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def entries(
        self,
        *,
        agent_id: str | None = None,
        state: TaskQueueState | None = None,
        limit: int = 100,
    ) -> tuple[TaskQueueEntry, ...]:
        """Entries in the given state, highest priority and oldest first."""
        model: Any = AsyncTaskRunQueueRecord
        try:
            async with self._storage.connection():
                query: Any = model.query()
                if agent_id is not None:
                    query = query.where(model.c.agent_id == agent_id)
                if state is not None:
                    query = query.where(model.c.state == state.value)
                query = query.order_by(
                    (model.c.priority, "DESC"), model.c.created_at, model.c.run_id
                ).limit(max(limit, 0))
                return tuple(QueueRows.entry(row) for row in await query.all())
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    async def stats(self, *, now: datetime, agent_id: str | None = None) -> TaskQueueStats:
        """Counts of queue entries by state at one instant."""
        model: Any = AsyncTaskRunQueueRecord
        moment = QueueTimes.stored(now)
        try:
            async with self._storage.connection():
                counts: dict[TaskQueueState, int] = {}
                for state in TaskQueueState:
                    query: Any = model.query()
                    if agent_id is not None:
                        query = query.where(model.c.agent_id == agent_id)
                    counts[state] = int(await query.where(model.c.state == state.value).count())
                ready: Any = model.query()
                if agent_id is not None:
                    ready = ready.where(model.c.agent_id == agent_id)
                ready = ready.where(model.c.state == TaskQueueState.QUEUED.value)
                ready = ready.where(model.c.available_at <= moment)
                active: Any = model.query()
                if agent_id is not None:
                    active = active.where(model.c.agent_id == agent_id)
                active = active.where(model.c.state == TaskQueueState.CLAIMED.value)
                active = active.where(model.c.lease_until > moment)
                expired: Any = model.query()
                if agent_id is not None:
                    expired = expired.where(model.c.agent_id == agent_id)
                expired = expired.where(model.c.state == TaskQueueState.CLAIMED.value)
                expired = expired.where(model.c.lease_until <= moment)
                return TaskQueueStats(
                    queued=counts[TaskQueueState.QUEUED],
                    claimed=counts[TaskQueueState.CLAIMED],
                    completed=counts[TaskQueueState.COMPLETED],
                    failed=counts[TaskQueueState.FAILED],
                    cancelled=counts[TaskQueueState.CANCELLED],
                    ready=int(await ready.count()),
                    active_leases=int(await active.count()),
                    expired_leases=int(await expired.count()),
                )
        except Exception as exc:  # noqa: BLE001
            raise self._unavailable(exc) from exc

    # ---- internals ----------------------------------------------------------

    @staticmethod
    def _unavailable(exc: BaseException) -> StorageUnavailable:
        """One normalized diagnosis for a failed queue operation."""
        return StorageUnavailable(
            "task queue storage is unavailable",
            details={"error": type(exc).__name__},
        )

    @staticmethod
    async def _entry(
        model: Any,
        run_id: UUID,
        now: datetime,
        lease_token: str | None,
    ) -> TaskQueueEntry:
        """The row's typed view, after checking the caller still holds its lease."""
        record: Any = await model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        entry = QueueRows.entry(record)
        if lease_token is not None:
            moment = QueueTimes.parsed(now)
            if moment is None:
                raise StorageUnavailable("a queue transition needs an instant")
            reason = TaskLeaseRules.lost_reason(entry, lease_token=lease_token, now=moment)
            if reason is not None:
                raise TaskLeaseLost(run_id, reason=reason)
        return entry

    @staticmethod
    async def _lost(run_id: UUID, lease_token: str, now: datetime) -> TaskLeaseLost:
        """Why a compare-and-set for a lease was refused."""
        model: Any = AsyncTaskRunQueueRecord
        record: Any = await model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        moment = QueueTimes.parsed(now)
        if moment is None:
            raise StorageUnavailable("a queue transition needs an instant")
        reason = TaskLeaseRules.lost_reason(
            QueueRows.entry(record), lease_token=lease_token, now=moment
        )
        return TaskLeaseLost(run_id, reason=reason or "lease is no longer held")

    @staticmethod
    async def _reload(run_id: UUID) -> TaskQueueEntry:
        """The current row of one run after a successful transition."""
        model: Any = AsyncTaskRunQueueRecord
        record: Any = await model.query().where(model.c.run_id == QueueRows.run_key(run_id)).one()
        if record is None:
            raise TaskQueueEntryNotFound(run_id)
        return QueueRows.entry(record)


__all__ = [
    "AsyncDatabaseTaskManager",
    "DatabaseTaskManager",
    "PORT_ERRORS",
    "QueueRows",
    "QueueUpdates",
]
