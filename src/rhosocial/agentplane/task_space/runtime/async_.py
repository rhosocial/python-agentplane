# src/rhosocial/agentplane/task_space/runtime/async_.py

"""The asynchronous task-space runtime skeleton.

Same operations and rules as the synchronous runtime, with every catalog and
store call awaited. It shares the pure state machine and contract models; it
never imports the synchronous track.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import UUID

from ...assist.tools.calendar_tool import Clock, SystemClock
from ...assist.turns import IsoInstant
from ...errors import ValidationError
from ..catalog import AsyncTaskSpaceCatalog
from ..definitions import (
    AGENT_ID_PATTERN,
    TaskSpaceVersion,
    TaskTypeSpec,
)
from ..machine import TaskAdvance, TaskSpaceMachine
from ..runs import (
    AsyncTaskRunStore,
    TaskEvent,
    TaskExecutionManifest,
    TaskPermissionSnapshot,
    TaskRun,
    TaskRunCommit,
    TaskRunConflict,
    TaskRunNotFound,
    TaskRunOpen,
    TaskSpaceVersionNotFound,
    TaskSpaceVersionUnavailable,
    TaskStepCompletion,
    TaskStepRecord,
    TaskTypeNotDeclared,
    TaskWait,
)
from .base import TaskOpenRequest


class AsyncTaskSpaceRuntime:
    """Asynchronous runtime: open, refine, advance and cancel task runs."""

    def __init__(
        self,
        *,
        agent_id: str,
        catalog: AsyncTaskSpaceCatalog,
        store: AsyncTaskRunStore,
        clock: Clock | None = None,
    ) -> None:
        if not isinstance(agent_id, str) or re.fullmatch(AGENT_ID_PATTERN, agent_id) is None:
            raise ValidationError(f"task space runtime agent_id {agent_id!r} is invalid")
        if not isinstance(catalog, AsyncTaskSpaceCatalog):
            raise ValidationError("task space runtime needs an AsyncTaskSpaceCatalog")
        if not isinstance(store, AsyncTaskRunStore):
            raise ValidationError("task space runtime needs an AsyncTaskRunStore")
        self._agent_id = agent_id
        self._catalog = catalog
        self._store = store
        self._clock = clock if clock is not None else SystemClock()

    @property
    def agent_id(self) -> str:
        return self._agent_id

    def _now(self) -> datetime:
        instant = self._clock.now(timezone.utc)
        return IsoInstant.normalize(instant, where="task space runtime now")

    async def open(self, request: TaskOpenRequest) -> TaskRun:
        if not isinstance(request, TaskOpenRequest):
            raise ValidationError(f"task runtime opens TaskOpenRequest, got {request!r}")
        version = await self._catalog.active(self._agent_id)
        if version is None or not version.accepts_new_runs:
            raise TaskSpaceVersionUnavailable(
                "no active task space version accepts new runs",
                details={"agent_id": self._agent_id},
            )
        if version.agent_id != self._agent_id:
            raise TaskSpaceVersionUnavailable(
                "active task space version belongs to a different agent",
                details={"agent_id": self._agent_id, "version_agent_id": version.agent_id},
            )
        if request.expected_version is not None and version.version != request.expected_version:
            raise TaskSpaceVersionUnavailable(
                "active task space version changed since the request was prepared",
                details={
                    "agent_id": self._agent_id,
                    "expected_version": request.expected_version,
                    "active_version": version.version,
                },
            )
        task_type = version.definition.find_task_type(request.task_type_id)
        if task_type is None:
            raise TaskTypeNotDeclared(self._agent_id, version.version, request.task_type_id)
        parameters = TaskSpaceMachine.validate_parameters(task_type, request.parameters)
        instant = self._now()
        expires_at = instant + timedelta(seconds=task_type.limits.ttl_seconds)
        ttl_seconds = task_type.limits.ttl_seconds
        if request.permission_ttl_seconds is not None:
            ttl_seconds = min(ttl_seconds, request.permission_ttl_seconds)
        permissions = TaskPermissionSnapshot(
            subject=request.subject,
            scopes=request.user_scopes,
            captured_at=instant,
            expires_at=instant + timedelta(seconds=ttl_seconds),
        )
        manifest = TaskExecutionManifest(
            agent_id=self._agent_id,
            space_version=version.version,
            content_hash=version.content_hash,
            task_type_id=task_type.task_type_id,
            created_at=instant,
            prompt_template_version=request.prompt_template_version,
            model_id=request.model_id,
            tool_specs_hash=request.tool_specs_hash,
            code_version=request.code_version,
            prepared_ref=request.prepared_ref,
            template_hash=request.template_hash,
            prepared_reused=request.prepared_reused,
        )
        command = TaskRunOpen(
            agent_id=self._agent_id,
            space_version=version.version,
            content_hash=version.content_hash,
            task_type_id=task_type.task_type_id,
            subject=request.subject,
            parameters=parameters,
            annotations=request.annotations,
            entry_step_id=task_type.workflow.entry_step_id,
            created_at=instant,
            expires_at=expires_at,
            manifest=manifest,
            permissions=permissions,
            template_id=request.template_id,
            prepared_ref=request.prepared_ref,
        )
        return await self._store.open(command)

    async def get(self, run_id: UUID) -> TaskRun:
        return await self._run(run_id)

    async def events_after(self, run_id: UUID, seq: int, *, limit: int) -> tuple[TaskEvent, ...]:
        await self._run(run_id)
        return await self._store.events_after(run_id, seq, limit=limit)

    async def step_records(
        self,
        run_id: UUID,
        *,
        after_sequence: int = 0,
        limit: int = 100,
    ) -> tuple[TaskStepRecord, ...]:
        await self._run(run_id)
        return await self._store.step_records(run_id, after_sequence=after_sequence, limit=limit)

    async def start(self, run_id: UUID, *, expected_revision: int) -> TaskRun:
        run, version, _ = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.start(run, version, now=self._now())
        return await self._commit(run, advance)

    async def refine(
        self,
        run_id: UUID,
        updates: Mapping[str, Any],
        *,
        expected_revision: int,
    ) -> TaskRun:
        run, version, task_type = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.refine(run, version, task_type, updates, now=self._now())
        return await self._commit(run, advance)

    async def wait_for_input(
        self,
        run_id: UUID,
        *,
        wait: TaskWait,
        expected_revision: int,
    ) -> TaskRun:
        run, version, _ = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.wait_for_input(run, version, wait=wait, now=self._now())
        return await self._commit(run, advance)

    async def resume(self, run_id: UUID, *, expected_revision: int) -> TaskRun:
        run, version, _ = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.resume(run, version, now=self._now())
        return await self._commit(run, advance)

    async def record_tool_call(
        self,
        run_id: UUID,
        *,
        tool_name: str,
        expected_revision: int,
    ) -> TaskRun:
        run, version, task_type = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.record_tool_call(
            run, version, task_type, tool_name=tool_name, now=self._now()
        )
        return await self._commit(run, advance)

    async def record_step(
        self,
        run_id: UUID,
        *,
        completion: TaskStepCompletion,
        expected_revision: int,
    ) -> TaskRun:
        run, version, task_type = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.record_step(
            run,
            version,
            task_type,
            completion=completion,
            now=self._now(),
        )
        return await self._commit(run, advance)

    async def cancel(
        self,
        run_id: UUID,
        *,
        expected_revision: int,
        reason: str = "",
    ) -> TaskRun:
        run, version, _ = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.cancel(run, version, reason=reason, now=self._now())
        return await self._commit(run, advance)

    async def note(
        self,
        run_id: UUID,
        *,
        code: str,
        message: str = "",
        expected_revision: int,
    ) -> TaskRun:
        """Record one neutral note against a live run; the state does not move."""
        run, version, _ = await self._loaded(run_id, expected_revision)
        advance = TaskSpaceMachine.note(
            run,
            version,
            code=code,
            message=message,
            now=self._now(),
        )
        return await self._commit(run, advance)

    async def expire(self, *, now: datetime | None = None) -> tuple[TaskRun, ...]:
        instant = self._now() if now is None else IsoInstant.normalize(now, where="task expiry")
        return await self._store.expire_due(self._agent_id, instant)

    async def _run(self, run_id: UUID) -> TaskRun:
        run = await self._store.get(run_id)
        if run is None:
            raise TaskRunNotFound(run_id)
        TaskSpaceMachine.ensure_agent(run, self._agent_id)
        return run

    async def _loaded(
        self, run_id: UUID, expected_revision: int
    ) -> tuple[TaskRun, TaskSpaceVersion, TaskTypeSpec]:
        run = await self._run(run_id)
        if run.revision != expected_revision:
            raise TaskRunConflict(
                run_id,
                expected_revision=expected_revision,
                actual_revision=run.revision,
            )
        version = await self._catalog.get(run.agent_id, run.space_version)
        if version is None:
            raise TaskSpaceVersionNotFound(run.agent_id, run.space_version)
        TaskSpaceMachine.ensure_binding(run, version)
        task_type = version.definition.find_task_type(run.task_type_id)
        if task_type is None:
            raise TaskTypeNotDeclared(run.agent_id, run.space_version, run.task_type_id)
        return run, version, task_type

    async def _commit(self, run: TaskRun, advance: TaskAdvance) -> TaskRun:
        return await self._store.commit(
            TaskRunCommit(
                run=advance.run,
                expected_revision=run.revision,
                events=advance.events,
                step_records=advance.step_records,
            )
        )
