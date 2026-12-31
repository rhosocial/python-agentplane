# src/rhosocial/agentplane/task_space/runs.py

"""Task-run records, append-only events and the task-space run store port.

A run is one task instance bound to an immutable ``(agent_id, version,
content_hash)`` triple. Its lifecycle is a small explicit state machine; every
change carries the revision the caller read, and events are numbered
contiguously so a worker or a UI can resume from the last event it saw.

The run also carries the subject's permission snapshot captured at open, the
typed wait while it waits for clarification or a human task, and the artifact
references it has produced. Step attempts are appended as typed records next to
the event stream so a finished run can be replayed without re-running tools.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from typing import Annotated, Any, Literal, Protocol, runtime_checkable
from uuid import UUID

from pydantic import (
    AwareDatetime,
    Field,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from ..assist.turns import IsoInstant
from ..errors import NotFound, StateConflict
from .base import TaskSpaceModel
from .definitions import (
    AGENT_ID_PATTERN,
    STEP_ID_PATTERN,
    TASK_TYPE_ID_PATTERN,
    TaskStepKind,
    TaskTransitionCondition,
)

HEX_DIGEST_PATTERN = r"^[0-9a-f]{64}$"


class TaskSpaceNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """No task space (agent) is known to the catalog."""

    code = "task_space_not_found"

    def __init__(self, agent_id: str) -> None:
        super().__init__(
            f"task space {agent_id!r} does not exist",
            details={"agent_id": agent_id},
        )
        self.agent_id = agent_id


class TaskSpaceVersionNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """The requested task-space version is not in the catalog."""

    code = "task_space_version_not_found"

    def __init__(self, agent_id: str, version: int) -> None:
        super().__init__(
            f"task space {agent_id!r} has no version {version}",
            details={"agent_id": agent_id, "version": version},
        )
        self.agent_id = agent_id
        self.version = version


class TaskSpaceVersionConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """A version cannot make the requested lifecycle move."""

    code = "task_space_version_conflict"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message, details=details)


class TaskSpaceVersionUnavailable(StateConflict):  # noqa: N818 - the semantic name is the contract
    """No active version exists, or the version no longer accepts progress."""

    code = "task_space_version_unavailable"

    def __init__(self, message: str, *, details: Mapping[str, Any] | None = None) -> None:
        super().__init__(message, details=details)


class TaskTypeNotDeclared(NotFound):  # noqa: N818 - the semantic name is the contract
    """The version does not declare the requested task type."""

    code = "task_type_not_declared"

    def __init__(self, agent_id: str, version: int, task_type_id: str) -> None:
        super().__init__(
            f"task space {agent_id!r} version {version} has no task type {task_type_id!r}",
            details={
                "agent_id": agent_id,
                "version": version,
                "task_type_id": task_type_id,
            },
        )
        self.agent_id = agent_id
        self.version = version
        self.task_type_id = task_type_id


class TaskRunNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """The run id is unknown to this store."""

    code = "task_run_not_found"

    def __init__(self, run_id: UUID) -> None:
        super().__init__(f"task run {run_id} does not exist", details={"run_id": str(run_id)})
        self.run_id = run_id


class TaskRunConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """``expected_revision`` is not the store's current revision."""

    code = "task_run_conflict"

    def __init__(self, run_id: UUID, *, expected_revision: int, actual_revision: int) -> None:
        super().__init__(
            f"task run {run_id} is at revision {actual_revision}, not the expected "
            f"{expected_revision}",
            details={
                "run_id": str(run_id),
                "expected_revision": expected_revision,
                "actual_revision": actual_revision,
            },
        )
        self.run_id = run_id
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision


class TaskStepAttemptConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """A step record already exists for this run, step and attempt."""

    code = "task_step_attempt_conflict"

    def __init__(self, run_id: UUID, *, step_id: str, attempt: int) -> None:
        super().__init__(
            f"task run {run_id} already records step {step_id!r} attempt {attempt}",
            details={"run_id": str(run_id), "step_id": step_id, "attempt": attempt},
        )
        self.run_id = run_id
        self.step_id = step_id
        self.attempt = attempt


class TaskRunStateConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The run's state does not permit the requested transition."""

    code = "task_run_state_conflict"

    def __init__(
        self,
        run_id: UUID,
        state: TaskRunState,
        target: TaskRunState | None = None,
    ) -> None:
        action = f"move to {target.value}" if target is not None else "perform this operation"
        super().__init__(
            f"task run {run_id} in state {state.value} cannot {action}",
            details={
                "run_id": str(run_id),
                "state": state.value,
                **({} if target is None else {"target": target.value}),
            },
        )
        self.run_id = run_id
        self.state = state
        self.target = target


class TaskRunExpired(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The run's deadline passed; it can no longer advance."""

    code = "task_run_expired"

    def __init__(self, run_id: UUID, *, expires_at: datetime) -> None:
        super().__init__(
            f"task run {run_id} expired at {IsoInstant.encode(expires_at)}",
            details={
                "run_id": str(run_id),
                "expires_at": IsoInstant.encode(expires_at),
            },
        )
        self.run_id = run_id
        self.expires_at = expires_at


class TaskLimitExceeded(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The run would exceed a declared task limit."""

    code = "task_limit_exceeded"

    def __init__(self, run_id: UUID, *, limit: str, maximum: int) -> None:
        super().__init__(
            f"task run {run_id} exceeds its {limit} limit of {maximum}",
            details={"run_id": str(run_id), "limit": limit, "maximum": maximum},
        )
        self.run_id = run_id
        self.limit = limit
        self.maximum = maximum


class TaskRunState(str, Enum):
    """Lifecycle of one task run."""

    PENDING = "pending"
    RUNNING = "running"
    WAITING_INPUT = "waiting_input"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    @classmethod
    def transitions(cls) -> dict[TaskRunState, frozenset[TaskRunState]]:
        return {
            cls.PENDING: frozenset({cls.RUNNING, cls.CANCELLED, cls.EXPIRED}),
            cls.RUNNING: frozenset(
                {
                    cls.WAITING_INPUT,
                    cls.COMPLETED,
                    cls.FAILED,
                    cls.CANCELLED,
                    cls.EXPIRED,
                }
            ),
            cls.WAITING_INPUT: frozenset({cls.RUNNING, cls.CANCELLED, cls.EXPIRED}),
            cls.COMPLETED: frozenset(),
            cls.FAILED: frozenset(),
            cls.CANCELLED: frozenset(),
            cls.EXPIRED: frozenset(),
        }

    def can_move_to(self, target: TaskRunState) -> bool:
        return target in TaskRunState.transitions()[self]

    @property
    def terminal(self) -> bool:
        return not TaskRunState.transitions()[self]


class TaskEventKind(str, Enum):
    """The kinds of event a task run records."""

    CREATED = "created"
    STARTED = "started"
    PARAMETERS_REFINED = "parameters_refined"
    TOOL_CALL_RECORDED = "tool_call_recorded"
    STEP_RECORDED = "step_recorded"
    WAITING_INPUT = "waiting_input"
    RESUMED = "resumed"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class TaskWaitKind(str, Enum):
    """Why a run waits for input."""

    CLARIFICATION = "clarification"
    HUMAN_TASK = "human_task"


class TaskWait(TaskSpaceModel):
    """The typed wait that keeps a run in ``waiting_input``.

    A clarification wait is the user's own conversational input; a human-task
    wait names the HITL UserTask (``ref_id``) the user completes on its page.
    """

    kind: TaskWaitKind = TaskWaitKind.CLARIFICATION
    reason: str = ""
    ref_id: str | None = Field(default=None, min_length=1)
    deadline: AwareDatetime | None = None
    required_fields: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _wait_is_consistent(self) -> TaskWait:
        if self.kind is TaskWaitKind.HUMAN_TASK and self.ref_id is None:
            raise ValueError("a human-task wait needs the user task id as ref_id")
        if any(not item.strip() for item in self.required_fields):
            raise ValueError("wait required_fields must not contain blank names")
        if len(set(self.required_fields)) != len(self.required_fields):
            raise ValueError("wait required_fields must be unique")
        return self


class TaskPermissionSnapshot(TaskSpaceModel):
    """The subject's scopes captured when the run was opened.

    The snapshot makes the user's authority available to a background worker
    that no longer has a browser session. It can only narrow the system and
    task envelopes; a live scope set later supplied to the gate further
    narrows it. Once ``expires_at`` passes, tools are refused.
    """

    subject: str = Field(min_length=1)
    scopes: tuple[str, ...] = ()
    captured_at: AwareDatetime
    expires_at: AwareDatetime

    @field_validator("scopes")
    @classmethod
    def _scopes_are_normalised(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(scope, str) or not scope.strip() for scope in value):
            raise ValueError("permission snapshot scopes must be non-empty strings")
        return tuple(sorted(set(value)))

    @model_validator(mode="after")
    def _window_is_valid(self) -> TaskPermissionSnapshot:
        if self.expires_at <= self.captured_at:
            raise ValueError("permission snapshot expires_at must be later than captured_at")
        return self


class TaskStepStatus(str, Enum):
    """How one step attempt ended."""

    COMPLETED = "completed"
    FAILED = "failed"
    REFUSED = "refused"

    @classmethod
    def from_condition(cls, condition: TaskTransitionCondition) -> TaskStepStatus:
        return cls(condition.value)


class TaskModelUsage(TaskSpaceModel):
    """Model usage accounting for one step attempt."""

    model_id: str = ""
    requests: StrictInt = Field(default=0, ge=0)
    prompt_tokens: StrictInt = Field(default=0, ge=0)
    completion_tokens: StrictInt = Field(default=0, ge=0)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens


class TaskToolInvocation(TaskSpaceModel):
    """The gate's decision for one tool call plus compact result digests."""

    tool_name: str = Field(min_length=1)
    allowed: StrictBool
    reason: str = ""
    arguments_digest: str = ""
    result_digest: str = ""

    @model_validator(mode="after")
    def _refusal_has_reason(self) -> TaskToolInvocation:
        if not self.allowed and not self.reason:
            raise ValueError("a refused tool invocation needs a reason")
        return self


class TaskArtifactRef(TaskSpaceModel):
    """One immutable, content-addressed artifact produced by a step."""

    name: str = Field(min_length=1)
    media_type: str = Field(min_length=1)
    content_hash: str = Field(pattern=HEX_DIGEST_PATTERN)
    size_bytes: StrictInt = Field(ge=0)
    storage_key: str = Field(min_length=1)
    step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    created_at: AwareDatetime

    @field_validator("name", "media_type", "storage_key")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("artifact fields must not be blank")
        return value


class TaskStepRecordDraft(TaskSpaceModel):
    """One step attempt before the store assigns its contiguous ``sequence``."""

    step_id: str = Field(pattern=STEP_ID_PATTERN)
    kind: TaskStepKind
    ref_id: str = Field(min_length=1)
    attempt: StrictInt = Field(default=1, ge=1)
    status: TaskStepStatus
    inputs: dict[str, Any] = Field(default_factory=dict)
    output: dict[str, Any] | None = None
    tool_calls: tuple[TaskToolInvocation, ...] = ()
    usage: TaskModelUsage | None = None
    human_task_id: str | None = Field(default=None, min_length=1)
    artifacts: tuple[TaskArtifactRef, ...] = ()
    started_at: AwareDatetime
    finished_at: AwareDatetime

    @field_validator("ref_id")
    @classmethod
    def _ref_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("step record ref_id must not be blank")
        return value

    @model_validator(mode="after")
    def _record_is_consistent(self) -> TaskStepRecordDraft:
        if self.finished_at < self.started_at:
            raise ValueError("finished_at must not precede started_at")
        if self.status is not TaskStepStatus.COMPLETED and self.output is not None:
            raise ValueError("only a completed step record may carry output")
        if self.kind is TaskStepKind.HUMAN and self.human_task_id is None:
            raise ValueError("a human step record needs its user task id")
        if self.kind is not TaskStepKind.HUMAN and self.human_task_id is not None:
            raise ValueError("only a human step record carries human_task_id")
        if self.artifacts:
            if self.status is not TaskStepStatus.COMPLETED:
                raise ValueError("only a completed step record may carry artifacts")
            names = [artifact.name for artifact in self.artifacts]
            if len(set(names)) != len(names):
                raise ValueError("step record artifact names must be unique")
        return self


class TaskStepRecord(TaskStepRecordDraft):
    """One stored step attempt, numbered contiguously from 1 per run."""

    run_id: UUID
    sequence: StrictInt = Field(ge=1)


class TaskStepCompletion(TaskSpaceModel):
    """The typed submission an executor makes when the current step ends."""

    step_id: str = Field(pattern=STEP_ID_PATTERN)
    condition: TaskTransitionCondition
    output: dict[str, Any] | None = None
    attempt: StrictInt = Field(default=1, ge=1)
    inputs: dict[str, Any] = Field(default_factory=dict)
    tool_calls: tuple[TaskToolInvocation, ...] = ()
    usage: TaskModelUsage | None = None
    human_task_id: str | None = Field(default=None, min_length=1)
    artifacts: tuple[TaskArtifactRef, ...] = ()
    started_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _completion_is_consistent(self) -> TaskStepCompletion:
        if self.condition is not TaskTransitionCondition.COMPLETED:
            if self.output is not None:
                raise ValueError("only a completed step submission may carry output")
            if self.artifacts:
                raise ValueError("only a completed step submission may carry artifacts")
        if self.artifacts:
            names = [artifact.name for artifact in self.artifacts]
            if len(set(names)) != len(names):
                raise ValueError("step completion artifact names must be unique")
        return self


class TaskExecutionManifest(TaskSpaceModel):
    """What was fixed when the run was created, for replay and audit.

    The version/content hash binds the task-space definition. The optional
    fields identify the prompt template, model, tool-spec digest and code
    revision the host executes with; they are opaque strings to the framework.

    When the run reuses a published template, ``prepared_ref`` names the
    prepared artifact the run executes from, ``template_hash`` digests the
    template content it was prepared from and ``prepared_reused`` records that
    an existing preparation was reused instead of building a new one. These
    stay typed fields: reuse is never a loose flag inside a payload dictionary.
    """

    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    space_version: StrictInt = Field(gt=0)
    content_hash: str = Field(pattern=HEX_DIGEST_PATTERN)
    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    created_at: AwareDatetime
    prompt_template_version: str = ""
    model_id: str = ""
    tool_specs_hash: str = ""
    code_version: str = ""
    prepared_ref: str = ""
    template_hash: str = ""
    prepared_reused: StrictBool = False

    @field_validator("prepared_ref", "template_hash")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("manifest template identifiers must not be blank when given")
        return value


class TaskRun(TaskSpaceModel):
    """One immutable snapshot of a task run."""

    run_id: UUID
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    space_version: StrictInt = Field(gt=0)
    content_hash: str = Field(pattern=HEX_DIGEST_PATTERN)
    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    subject: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    state: TaskRunState
    current_step_id: str | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime
    expires_at: AwareDatetime
    manifest: TaskExecutionManifest
    permissions: TaskPermissionSnapshot
    template_id: str = ""
    prepared_ref: str = ""
    wait: TaskWait | None = None
    artifacts: tuple[TaskArtifactRef, ...] = ()
    revision: StrictInt = Field(default=0, ge=0)
    steps_completed: StrictInt = Field(default=0, ge=0)
    tool_calls: StrictInt = Field(default=0, ge=0)
    output: dict[str, Any] | None = None
    failure: str | None = None
    finished_at: AwareDatetime | None = None

    @field_validator("template_id", "prepared_ref")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("run template identifiers must not be blank when given")
        return value

    @model_validator(mode="after")
    def _record_is_consistent(self) -> TaskRun:
        if (
            self.manifest.agent_id != self.agent_id
            or self.manifest.space_version != self.space_version
            or self.manifest.content_hash != self.content_hash
            or self.manifest.task_type_id != self.task_type_id
            or self.manifest.prepared_ref != self.prepared_ref
        ):
            raise ValueError("run manifest does not match the run binding")
        if self.manifest.created_at != self.created_at:
            raise ValueError("run manifest created_at must match the run created_at")
        if (
            self.permissions.subject != self.subject
            or self.permissions.captured_at != self.created_at
        ):
            raise ValueError("run permission snapshot does not match the run binding")
        if self.permissions.expires_at > self.expires_at:
            raise ValueError("permission snapshot must not outlive the run")
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at must be later than created_at")
        if self.state.terminal:
            if self.current_step_id is not None:
                raise ValueError("a terminal task run has no current_step_id")
            if self.finished_at is None:
                raise ValueError("a terminal task run needs finished_at")
            if self.finished_at < self.updated_at:
                raise ValueError("finished_at must not precede updated_at")
        else:
            if not self.current_step_id:
                raise ValueError("a non-terminal task run needs current_step_id")
            if self.finished_at is not None:
                raise ValueError("a non-terminal task run has no finished_at")
        if self.state is TaskRunState.WAITING_INPUT:
            if self.wait is None:
                raise ValueError("a waiting task run needs a typed wait")
        elif self.wait is not None:
            raise ValueError("only a waiting task run carries wait")
        if self.state is TaskRunState.FAILED:
            if not self.failure:
                raise ValueError("a failed task run needs a failure message")
        elif self.failure is not None:
            raise ValueError("only a failed task run carries failure")
        if self.output is not None and self.state is not TaskRunState.COMPLETED:
            raise ValueError("only a completed task run may carry output")
        if self.artifacts:
            if self.state is TaskRunState.PENDING:
                raise ValueError("a pending task run has no artifacts")
            names = [artifact.name for artifact in self.artifacts]
            if len(set(names)) != len(names):
                raise ValueError("task run artifact names must be unique")
        return self

    @property
    def terminal(self) -> bool:
        return self.state.terminal


class TaskRunOpen(TaskSpaceModel):
    """The store command that creates a pending run and its first event."""

    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    space_version: StrictInt = Field(gt=0)
    content_hash: str = Field(pattern=HEX_DIGEST_PATTERN)
    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    subject: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    entry_step_id: str = Field(min_length=1)
    created_at: AwareDatetime
    expires_at: AwareDatetime
    manifest: TaskExecutionManifest
    permissions: TaskPermissionSnapshot
    template_id: str = ""
    prepared_ref: str = ""

    @field_validator("template_id", "prepared_ref")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("open template identifiers must not be blank when given")
        return value

    @model_validator(mode="after")
    def _open_is_consistent(self) -> TaskRunOpen:
        if self.expires_at <= self.created_at:
            raise ValueError("expires_at must be later than created_at")
        if (
            self.manifest.agent_id != self.agent_id
            or self.manifest.space_version != self.space_version
            or self.manifest.content_hash != self.content_hash
            or self.manifest.task_type_id != self.task_type_id
            or self.manifest.created_at != self.created_at
            or self.manifest.prepared_ref != self.prepared_ref
        ):
            raise ValueError("open manifest does not match the open binding")
        if (
            self.permissions.subject != self.subject
            or self.permissions.captured_at != self.created_at
        ):
            raise ValueError("open permission snapshot does not match the open binding")
        if self.permissions.expires_at > self.expires_at:
            raise ValueError("permission snapshot must not outlive the run")
        return self


class TaskEventPayload(TaskSpaceModel):
    """Base for typed event payloads; ``kind`` discriminates the union."""

    kind: TaskEventKind


class TaskCreatedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.CREATED] = TaskEventKind.CREATED
    entry_step_id: str = Field(min_length=1)


class TaskStartedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.STARTED] = TaskEventKind.STARTED


class TaskParametersRefinedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.PARAMETERS_REFINED] = TaskEventKind.PARAMETERS_REFINED
    keys: tuple[str, ...] = ()


class TaskToolCallRecordedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.TOOL_CALL_RECORDED] = TaskEventKind.TOOL_CALL_RECORDED
    tool_name: str = Field(min_length=1)


class TaskStepRecordedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.STEP_RECORDED] = TaskEventKind.STEP_RECORDED
    step_id: str = Field(pattern=STEP_ID_PATTERN)
    condition: TaskTransitionCondition
    next_step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)
    attempt: StrictInt = Field(default=1, ge=1)


class TaskWaitingInputEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.WAITING_INPUT] = TaskEventKind.WAITING_INPUT
    wait: TaskWait


class TaskResumedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.RESUMED] = TaskEventKind.RESUMED


class TaskCompletedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.COMPLETED] = TaskEventKind.COMPLETED


class TaskFailedEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.FAILED] = TaskEventKind.FAILED
    failure: str = Field(min_length=1)


class TaskCancelledEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.CANCELLED] = TaskEventKind.CANCELLED
    reason: str = ""


class TaskExpiredEventPayload(TaskEventPayload):
    kind: Literal[TaskEventKind.EXPIRED] = TaskEventKind.EXPIRED
    expires_at: AwareDatetime


TASK_EVENT_PAYLOAD = Annotated[
    TaskCreatedEventPayload
    | TaskStartedEventPayload
    | TaskParametersRefinedEventPayload
    | TaskToolCallRecordedEventPayload
    | TaskStepRecordedEventPayload
    | TaskWaitingInputEventPayload
    | TaskResumedEventPayload
    | TaskCompletedEventPayload
    | TaskFailedEventPayload
    | TaskCancelledEventPayload
    | TaskExpiredEventPayload,
    Field(discriminator="kind"),
]


class TaskEventDraft(TaskSpaceModel):
    """One event before the store assigns its contiguous ``seq``."""

    kind: TaskEventKind
    at: AwareDatetime
    payload: TASK_EVENT_PAYLOAD

    @model_validator(mode="after")
    def _payload_matches_kind(self) -> TaskEventDraft:
        if self.payload.kind is not self.kind:
            raise ValueError("event payload kind must match the event kind")
        return self


class TaskEvent(TaskSpaceModel):
    """One stored task event, numbered contiguously from 1 per run."""

    run_id: UUID
    seq: StrictInt = Field(ge=1)
    kind: TaskEventKind
    at: AwareDatetime
    payload: TASK_EVENT_PAYLOAD

    @model_validator(mode="after")
    def _payload_matches_kind(self) -> TaskEvent:
        if self.payload.kind is not self.kind:
            raise ValueError("event payload kind must match the event kind")
        return self


class TaskRunCommit(TaskSpaceModel):
    """One compare-and-swap commit: check revision, replace run, append records."""

    run: TaskRun
    expected_revision: StrictInt = Field(ge=0)
    events: tuple[TaskEventDraft, ...] = Field(default=(), max_length=100)
    step_records: tuple[TaskStepRecordDraft, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def _revision_matches_run(self) -> TaskRunCommit:
        if self.run.revision != self.expected_revision:
            raise ValueError("run.revision must equal expected_revision")
        return self


@runtime_checkable
class TaskRunStore(Protocol):
    """Synchronous persistence port for task runs and their event streams.

    Implementations enforce optimistic concurrency on ``revision``, keep the
    immutable binding fields unchanged, assign contiguous event ``seq`` values
    and step-record ``sequence`` values, reject duplicate ``(step_id, attempt)``
    step records, and never mutate a terminal run except via :meth:`expire_due`
    for overdue non-terminal runs.
    """

    def open(self, request: TaskRunOpen) -> TaskRun: ...

    def get(self, run_id: UUID) -> TaskRun | None: ...

    def commit(self, change: TaskRunCommit) -> TaskRun: ...

    def events_after(self, run_id: UUID, seq: int, *, limit: int) -> tuple[TaskEvent, ...]: ...

    def step_records(
        self, run_id: UUID, *, after_sequence: int = 0, limit: int = 100
    ) -> tuple[TaskStepRecord, ...]: ...

    def expire_due(self, agent_id: str, now: datetime) -> tuple[TaskRun, ...]: ...


@runtime_checkable
class AsyncTaskRunStore(Protocol):
    """Asynchronous persistence port; same methods as :class:`TaskRunStore`."""

    async def open(self, request: TaskRunOpen) -> TaskRun: ...

    async def get(self, run_id: UUID) -> TaskRun | None: ...

    async def commit(self, change: TaskRunCommit) -> TaskRun: ...

    async def events_after(
        self, run_id: UUID, seq: int, *, limit: int
    ) -> tuple[TaskEvent, ...]: ...

    async def step_records(
        self, run_id: UUID, *, after_sequence: int = 0, limit: int = 100
    ) -> tuple[TaskStepRecord, ...]: ...

    async def expire_due(self, agent_id: str, now: datetime) -> tuple[TaskRun, ...]: ...
