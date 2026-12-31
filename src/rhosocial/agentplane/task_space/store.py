# src/rhosocial/agentplane/task_space/store.py

"""The reusable in-memory run ledger and its concurrency rules.

The ledger is purpose-neutral state used by the sync and async in-memory
adapters. A real database-backed store implements the same rules transactionally:
revision CAS, immutable run binding, contiguous events and step records and
deadline expiry.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID, uuid4

from ..assist.turns import IsoInstant
from ..errors import ValidationError
from .runs import (
    TaskCreatedEventPayload,
    TaskEvent,
    TaskEventKind,
    TaskExpiredEventPayload,
    TaskRun,
    TaskRunCommit,
    TaskRunConflict,
    TaskRunNotFound,
    TaskRunOpen,
    TaskRunState,
    TaskRunStateConflict,
    TaskStepAttemptConflict,
    TaskStepRecord,
)

_IMMUTABLE_RUN_FIELDS = (
    "run_id",
    "agent_id",
    "space_version",
    "content_hash",
    "task_type_id",
    "subject",
    "created_at",
    "expires_at",
    "manifest",
    "permissions",
    "template_id",
    "prepared_ref",
    "annotations",
)


class TaskRunLedger:
    """In-memory state behind the reference sync/async run stores."""

    def __init__(self) -> None:
        self._runs: dict[UUID, TaskRun] = {}
        self._events: dict[UUID, list[TaskEvent]] = {}
        self._step_records: dict[UUID, list[TaskStepRecord]] = {}

    def open(self, request: TaskRunOpen) -> TaskRun:
        if not isinstance(request, TaskRunOpen):
            raise ValidationError(f"task run store opens TaskRunOpen, got {request!r}")
        run_id = uuid4()
        run = TaskRun(
            run_id=run_id,
            agent_id=request.agent_id,
            space_version=request.space_version,
            content_hash=request.content_hash,
            task_type_id=request.task_type_id,
            subject=request.subject,
            parameters=request.parameters,
            annotations=request.annotations,
            state=TaskRunState.PENDING,
            current_step_id=request.entry_step_id,
            created_at=request.created_at,
            updated_at=request.created_at,
            expires_at=request.expires_at,
            manifest=request.manifest,
            permissions=request.permissions,
            template_id=request.template_id,
            prepared_ref=request.prepared_ref,
        )
        stored = run.model_copy(deep=True)
        self._runs[run_id] = stored
        created = TaskEvent(
            run_id=run_id,
            seq=1,
            kind=TaskEventKind.CREATED,
            at=request.created_at,
            payload=TaskCreatedEventPayload(entry_step_id=request.entry_step_id),
        )
        self._events[run_id] = [created.model_copy(deep=True)]
        self._step_records[run_id] = []
        return stored.model_copy(deep=True)

    def get(self, run_id: UUID) -> TaskRun | None:
        found = self._runs.get(run_id)
        return None if found is None else found.model_copy(deep=True)

    def commit(self, change: TaskRunCommit) -> TaskRun:
        if not isinstance(change, TaskRunCommit):
            raise ValidationError(f"task run store commits TaskRunCommit, got {change!r}")
        current = self._held(change.run.run_id)
        if current.terminal:
            raise TaskRunStateConflict(current.run_id, current.state)
        if change.expected_revision != current.revision:
            raise TaskRunConflict(
                current.run_id,
                expected_revision=change.expected_revision,
                actual_revision=current.revision,
            )
        self._ensure_binding(current, change.run)
        if change.run.state is not current.state and not current.state.can_move_to(
            change.run.state
        ):
            raise TaskRunStateConflict(current.run_id, current.state, change.run.state)
        stored = TaskRun.model_validate(
            {**change.run.model_dump(), "revision": current.revision + 1}
        ).model_copy(deep=True)
        existing_events = self._events[current.run_id]
        new_events = [
            TaskEvent(
                run_id=current.run_id,
                seq=len(existing_events) + offset + 1,
                kind=draft.kind,
                at=draft.at,
                payload=draft.payload,
            ).model_copy(deep=True)
            for offset, draft in enumerate(change.events)
        ]
        existing_records = self._step_records[current.run_id]
        seen = {(item.step_id, item.attempt) for item in existing_records}
        new_records: list[TaskStepRecord] = []
        for offset, draft in enumerate(change.step_records):
            key = (draft.step_id, draft.attempt)
            if key in seen:
                raise TaskStepAttemptConflict(
                    current.run_id, step_id=draft.step_id, attempt=draft.attempt
                )
            seen.add(key)
            new_records.append(
                TaskStepRecord(
                    run_id=current.run_id,
                    sequence=len(existing_records) + offset + 1,
                    **draft.model_dump(),
                ).model_copy(deep=True)
            )
        self._runs[current.run_id] = stored
        existing_events.extend(new_events)
        existing_records.extend(new_records)
        return stored.model_copy(deep=True)

    def events_after(self, run_id: UUID, seq: int, *, limit: int) -> tuple[TaskEvent, ...]:
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise ValidationError("task events_after seq must not be negative")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("task events_after limit must be positive")
        self._held(run_id)
        matching = [event for event in self._events[run_id] if event.seq > seq][:limit]
        return tuple(event.model_copy(deep=True) for event in matching)

    def step_records(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> tuple[TaskStepRecord, ...]:
        if (
            isinstance(after_sequence, bool)
            or not isinstance(after_sequence, int)
            or after_sequence < 0
        ):
            raise ValidationError("task step_records after_sequence must not be negative")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("task step_records limit must be positive")
        self._held(run_id)
        matching = [item for item in self._step_records[run_id] if item.sequence > after_sequence][
            :limit
        ]
        return tuple(item.model_copy(deep=True) for item in matching)

    def expire_due(self, agent_id: str, now: datetime) -> tuple[TaskRun, ...]:
        instant = IsoInstant.normalize(now, where="task run expiry")
        changed: list[TaskRun] = []
        for run_id in sorted(self._runs):
            run = self._runs[run_id]
            if run.agent_id != agent_id or run.terminal or run.expires_at > instant:
                continue
            updated = TaskRun.model_validate(
                {
                    **run.model_dump(),
                    "state": TaskRunState.EXPIRED,
                    "current_step_id": None,
                    "wait": None,
                    "updated_at": instant,
                    "finished_at": instant,
                    "revision": run.revision + 1,
                }
            ).model_copy(deep=True)
            events = self._events[run_id]
            events.append(
                TaskEvent(
                    run_id=run_id,
                    seq=len(events) + 1,
                    kind=TaskEventKind.EXPIRED,
                    at=instant,
                    payload=TaskExpiredEventPayload(expires_at=run.expires_at),
                ).model_copy(deep=True)
            )
            self._runs[run_id] = updated
            changed.append(updated.model_copy(deep=True))
        return tuple(changed)

    def _held(self, run_id: UUID) -> TaskRun:
        run = self._runs.get(run_id)
        if run is None:
            raise TaskRunNotFound(run_id)
        return run

    @staticmethod
    def _ensure_binding(current: TaskRun, proposed: TaskRun) -> None:
        for name in _IMMUTABLE_RUN_FIELDS:
            if getattr(current, name) != getattr(proposed, name):
                raise ValidationError(f"task run commit may not change immutable field {name!r}")
