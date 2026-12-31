# src/rhosocial/agentplane/task_space/machine.py

"""Pure task-run state transitions.

Nothing here performs I/O. A runtime loads the run and its bound version,
calls one of these methods to get the next immutable run plus the events and
step records to append, and commits that advance through the store. Keeping
the transitions pure lets the sync and async runtimes share exactly the same
rules.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from ..assist.turns import IsoInstant
from ..errors import ValidationError
from .base import TaskSpaceModel
from .definitions import (
    TaskSpaceVersion,
    TaskStepKind,
    TaskStepSpec,
    TaskTransitionCondition,
    TaskTypeSpec,
)
from .runs import (
    TaskCancelledEventPayload,
    TaskCompletedEventPayload,
    TaskEventDraft,
    TaskEventKind,
    TaskFailedEventPayload,
    TaskLimitExceeded,
    TaskParametersRefinedEventPayload,
    TaskResumedEventPayload,
    TaskRun,
    TaskRunExpired,
    TaskRunState,
    TaskRunStateConflict,
    TaskSpaceVersionUnavailable,
    TaskStartedEventPayload,
    TaskStepCompletion,
    TaskStepRecordDraft,
    TaskStepRecordedEventPayload,
    TaskStepStatus,
    TaskToolCallRecordedEventPayload,
    TaskWait,
    TaskWaitingInputEventPayload,
)
from .schema import TaskPayloadSchema


class TaskAdvance(TaskSpaceModel):
    """One pure transition result: the next run plus records to append."""

    run: TaskRun
    events: tuple[TaskEventDraft, ...] = ()
    step_records: tuple[TaskStepRecordDraft, ...] = ()


class TaskSpaceMachine:
    """Static, I/O-free transition rules for task runs."""

    @staticmethod
    def validate_parameters(
        task_type: TaskTypeSpec, parameters: Mapping[str, Any]
    ) -> dict[str, Any]:
        if not isinstance(task_type, TaskTypeSpec):
            raise ValidationError(f"expected TaskTypeSpec, got {task_type!r}")
        native: Any = dict(parameters) if isinstance(parameters, Mapping) else parameters
        schema = TaskPayloadSchema(
            task_type.parameter_schema,
            closed_object=True,
            where="task parameter_schema",
        )
        return schema.validate(native, where="task parameters")

    @staticmethod
    def validate_output(
        task_type: TaskTypeSpec, output: Mapping[str, Any] | None
    ) -> dict[str, Any] | None:
        if output is None:
            if task_type.output_schema:
                TaskPayloadSchema(task_type.output_schema, where="task output_schema").validate(
                    None, where="task output"
                )
            return None
        native: Any = dict(output) if isinstance(output, Mapping) else output
        schema = TaskPayloadSchema(task_type.output_schema, where="task output_schema")
        return schema.validate(native, where="task output")

    @staticmethod
    def ensure_binding(run: TaskRun, version: TaskSpaceVersion) -> None:
        if not isinstance(run, TaskRun):
            raise ValidationError(f"expected TaskRun, got {run!r}")
        if not isinstance(version, TaskSpaceVersion):
            raise ValidationError(f"expected TaskSpaceVersion, got {version!r}")
        if (
            run.agent_id != version.agent_id
            or run.space_version != version.version
            or run.content_hash != version.content_hash
        ):
            raise TaskSpaceVersionUnavailable(
                "task run is not bound to this task space version",
                details={
                    "run_id": str(run.run_id),
                    "agent_id": run.agent_id,
                    "space_version": run.space_version,
                    "content_hash": run.content_hash,
                },
            )

    @staticmethod
    def ensure_progress_allowed(version: TaskSpaceVersion) -> None:
        if not version.accepts_progress:
            raise TaskSpaceVersionUnavailable(
                f"task space version {version.version} is {version.status.value} "
                "and accepts no progress",
                details={
                    "agent_id": version.agent_id,
                    "version": version.version,
                    "status": version.status.value,
                },
            )

    @staticmethod
    def ensure_agent(run: TaskRun, agent_id: str) -> None:
        if run.agent_id != agent_id:
            raise ValidationError(
                "task run belongs to a different agent than this runtime",
                details={"run_agent_id": run.agent_id, "runtime_agent_id": agent_id},
            )

    @staticmethod
    def ensure_state(run: TaskRun, required: frozenset[TaskRunState]) -> None:
        if run.state not in required:
            target = next(iter(required)) if len(required) == 1 else None
            raise TaskRunStateConflict(run.run_id, run.state, target)

    @staticmethod
    def ensure_live(run: TaskRun, now: datetime) -> datetime:
        instant = IsoInstant.normalize(now, where="task run operation at")
        if instant >= run.expires_at:
            raise TaskRunExpired(run.run_id, expires_at=run.expires_at)
        return instant

    @staticmethod
    def _evolve(run: TaskRun, **changes: Any) -> TaskRun:
        return TaskRun.model_validate({**run.model_dump(), **changes})

    @classmethod
    def start(cls, run: TaskRun, version: TaskSpaceVersion, *, now: datetime) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        cls.ensure_state(run, frozenset({TaskRunState.PENDING}))
        instant = cls.ensure_live(run, now)
        updated = cls._evolve(run, state=TaskRunState.RUNNING, updated_at=instant)
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.STARTED,
                    at=instant,
                    payload=TaskStartedEventPayload(),
                ),
            ),
        )

    @classmethod
    def refine(
        cls,
        run: TaskRun,
        version: TaskSpaceVersion,
        task_type: TaskTypeSpec,
        updates: Mapping[str, Any],
        *,
        now: datetime,
    ) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        if run.terminal:
            raise TaskRunStateConflict(run.run_id, run.state)
        if not isinstance(updates, Mapping):
            raise ValidationError("task parameter refinement must be a JSON object")
        instant = cls.ensure_live(run, now)
        merged = dict(run.parameters)
        merged.update(updates)
        validated = cls.validate_parameters(task_type, merged)
        updated = cls._evolve(run, parameters=validated, updated_at=instant)
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.PARAMETERS_REFINED,
                    at=instant,
                    payload=TaskParametersRefinedEventPayload(
                        keys=tuple(sorted(str(key) for key in updates))
                    ),
                ),
            ),
        )

    @classmethod
    def wait_for_input(
        cls,
        run: TaskRun,
        version: TaskSpaceVersion,
        *,
        wait: TaskWait,
        now: datetime,
    ) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        cls.ensure_state(run, frozenset({TaskRunState.RUNNING}))
        if not isinstance(wait, TaskWait):
            raise ValidationError(f"task wait must be a TaskWait, got {wait!r}")
        instant = cls.ensure_live(run, now)
        if wait.deadline is not None:
            if wait.deadline <= instant:
                raise ValidationError("task wait deadline must be later than now")
            if wait.deadline > run.expires_at:
                raise ValidationError("task wait deadline must not exceed the task run expiry")
        updated = cls._evolve(
            run,
            state=TaskRunState.WAITING_INPUT,
            wait=wait,
            updated_at=instant,
        )
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.WAITING_INPUT,
                    at=instant,
                    payload=TaskWaitingInputEventPayload(wait=wait),
                ),
            ),
        )

    @classmethod
    def resume(cls, run: TaskRun, version: TaskSpaceVersion, *, now: datetime) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        cls.ensure_state(run, frozenset({TaskRunState.WAITING_INPUT}))
        instant = cls.ensure_live(run, now)
        updated = cls._evolve(
            run,
            state=TaskRunState.RUNNING,
            wait=None,
            updated_at=instant,
        )
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.RESUMED,
                    at=instant,
                    payload=TaskResumedEventPayload(),
                ),
            ),
        )

    @classmethod
    def record_tool_call(
        cls,
        run: TaskRun,
        version: TaskSpaceVersion,
        task_type: TaskTypeSpec,
        *,
        tool_name: str,
        now: datetime,
    ) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        cls.ensure_state(run, frozenset({TaskRunState.RUNNING}))
        if not isinstance(tool_name, str) or not tool_name.strip():
            raise ValidationError("task tool call needs a non-empty tool_name")
        instant = cls.ensure_live(run, now)
        if run.tool_calls >= task_type.limits.max_tool_calls:
            raise TaskLimitExceeded(
                run.run_id,
                limit="max_tool_calls",
                maximum=task_type.limits.max_tool_calls,
            )
        updated = cls._evolve(run, tool_calls=run.tool_calls + 1, updated_at=instant)
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.TOOL_CALL_RECORDED,
                    at=instant,
                    payload=TaskToolCallRecordedEventPayload(tool_name=tool_name),
                ),
            ),
        )

    @classmethod
    def record_step(
        cls,
        run: TaskRun,
        version: TaskSpaceVersion,
        task_type: TaskTypeSpec,
        *,
        completion: TaskStepCompletion,
        now: datetime,
    ) -> TaskAdvance:
        cls.ensure_binding(run, version)
        cls.ensure_progress_allowed(version)
        cls.ensure_state(run, frozenset({TaskRunState.RUNNING}))
        instant = cls.ensure_live(run, now)
        if not isinstance(completion, TaskStepCompletion):
            raise ValidationError(
                f"task step completion must be a TaskStepCompletion, got {completion!r}"
            )
        step_id = completion.step_id
        condition = completion.condition
        if run.current_step_id != step_id:
            raise ValidationError(
                "step is not the task run's current step",
                details={
                    "run_id": str(run.run_id),
                    "current": run.current_step_id,
                    "step": step_id,
                },
            )
        step = task_type.workflow.step(step_id)
        if step is None:
            raise ValidationError(
                "step is not declared by the task type workflow",
                details={"task_type_id": task_type.task_type_id, "step": step_id},
            )
        if run.steps_completed >= task_type.limits.max_steps:
            raise TaskLimitExceeded(
                run.run_id,
                limit="max_steps",
                maximum=task_type.limits.max_steps,
            )
        if completion.started_at is not None and completion.started_at > instant:
            raise ValidationError("task step started_at must not be in the future")
        cls._ensure_step_submission(step, completion)
        transition = task_type.workflow.transition(step_id, condition)
        next_step_id = None if transition is None else transition.to_step_id
        events: list[TaskEventDraft] = [
            TaskEventDraft(
                kind=TaskEventKind.STEP_RECORDED,
                at=instant,
                payload=TaskStepRecordedEventPayload(
                    step_id=step_id,
                    condition=condition,
                    next_step_id=next_step_id,
                    attempt=completion.attempt,
                ),
            )
        ]
        artifacts = (*run.artifacts, *completion.artifacts)
        names = [artifact.name for artifact in artifacts]
        if len(set(names)) != len(names):
            raise ValidationError(
                "task run artifact names must be unique",
                details={"step": step_id, "artifact_names": names},
            )
        record_output: dict[str, Any] | None = None
        if next_step_id is not None:
            record_output = completion.output
            record_status = TaskStepStatus.from_condition(condition)
            updated = cls._evolve(
                run,
                state=TaskRunState.RUNNING,
                current_step_id=next_step_id,
                steps_completed=run.steps_completed + 1,
                artifacts=artifacts,
                updated_at=instant,
            )
        elif condition is TaskTransitionCondition.COMPLETED:
            record_output = cls.validate_output(task_type, completion.output)
            record_status = TaskStepStatus.COMPLETED
            updated = cls._evolve(
                run,
                state=TaskRunState.COMPLETED,
                current_step_id=None,
                steps_completed=run.steps_completed + 1,
                output=record_output,
                failure=None,
                artifacts=artifacts,
                updated_at=instant,
                finished_at=instant,
            )
            events.append(
                TaskEventDraft(
                    kind=TaskEventKind.COMPLETED,
                    at=instant,
                    payload=TaskCompletedEventPayload(),
                )
            )
        else:
            record_status = TaskStepStatus.from_condition(condition)
            failure = f"step {step_id!r} ended as {condition.value}"
            updated = cls._evolve(
                run,
                state=TaskRunState.FAILED,
                current_step_id=None,
                steps_completed=run.steps_completed + 1,
                output=None,
                failure=failure,
                artifacts=artifacts,
                updated_at=instant,
                finished_at=instant,
            )
            events.append(
                TaskEventDraft(
                    kind=TaskEventKind.FAILED,
                    at=instant,
                    payload=TaskFailedEventPayload(failure=failure),
                )
            )
        record = TaskStepRecordDraft(
            step_id=step_id,
            kind=step.kind,
            ref_id=step.ref_id,
            attempt=completion.attempt,
            status=record_status,
            inputs=completion.inputs,
            output=record_output,
            tool_calls=completion.tool_calls,
            usage=completion.usage,
            human_task_id=completion.human_task_id,
            artifacts=completion.artifacts,
            started_at=(completion.started_at if completion.started_at is not None else instant),
            finished_at=instant,
        )
        return TaskAdvance(
            run=updated,
            events=tuple(events),
            step_records=(record,),
        )

    @staticmethod
    def _ensure_step_submission(step: TaskStepSpec, completion: TaskStepCompletion) -> None:
        if step.kind is TaskStepKind.HUMAN and completion.human_task_id is None:
            raise ValidationError(
                "a human step completion needs human_task_id",
                details={"step": step.step_id},
            )
        if step.kind is not TaskStepKind.HUMAN and completion.human_task_id is not None:
            raise ValidationError(
                "only a human step completion carries human_task_id",
                details={"step": step.step_id},
            )

    @classmethod
    def cancel(
        cls,
        run: TaskRun,
        version: TaskSpaceVersion,
        *,
        reason: str,
        now: datetime,
    ) -> TaskAdvance:
        cls.ensure_binding(run, version)
        if run.terminal:
            raise TaskRunStateConflict(run.run_id, run.state)
        if not isinstance(reason, str):
            raise ValidationError("cancellation reason must be a string")
        instant = cls.ensure_live(run, now)
        updated = cls._evolve(
            run,
            state=TaskRunState.CANCELLED,
            current_step_id=None,
            wait=None,
            output=None,
            failure=None,
            updated_at=instant,
            finished_at=instant,
        )
        return TaskAdvance(
            run=updated,
            events=(
                TaskEventDraft(
                    kind=TaskEventKind.CANCELLED,
                    at=instant,
                    payload=TaskCancelledEventPayload(reason=reason),
                ),
            ),
        )
