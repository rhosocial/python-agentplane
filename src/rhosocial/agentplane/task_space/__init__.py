# src/rhosocial/agentplane/task_space/__init__.py

"""Runtime-enforced task spaces for agentplane agents.

A task space is the versioned envelope in which an agent executes one task:
the task types it may run, each type's closed parameter/output schemas, a
serialisable workflow graph, the tools and scopes a task may touch, and hard
limits (TTL, steps, tool calls). The runtime enforces the envelope; prompts
only describe it.

These contracts are Pydantic models, so validation and JSON serialisation are
provided by ``pydantic.BaseModel`` rather than hand-written code. The package
therefore requires the ``[pydantic]`` extra. Persistence is expressed as ports
(``TaskSpaceCatalog`` / ``TaskRunStore``); real tables and migrations belong
to the hosting application, not to the framework.

Three contract pieces belong to the application, not to the framework:

* :class:`TaskRunAnnotations` -- the run's own application fields, bounded JSON
  scalars that the framework never interprets and that are fixed at open;
* ``TaskEventKind.NOTE`` -- a neutral recorded fact, carrying a short code and a
  bounded message instead of free-form prose;
* :class:`TaskSpaceBinding` -- the explicit ``(agent_id, version, content_hash)``
  triple, so a deployment that publishes no task-space catalog can still drive
  the machine.

Concrete runtimes are loaded lazily so importing this facade never forces both
tracks into memory::

    from rhosocial.agentplane.task_space import TaskSpaceRuntime
    from rhosocial.agentplane.task_space import AsyncTaskSpaceRuntime
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .annotations import (
    ANNOTATION_KEY_PATTERN,
    MAX_ANNOTATION_INTEGER_DIGITS,
    MAX_ANNOTATION_VALUE_LENGTH,
    MAX_RUN_ANNOTATIONS,
    MAX_RUN_ANNOTATIONS_BYTES,
    TaskRunAnnotations,
)
from .base import TaskSpaceModel
from .catalog import AsyncTaskSpaceCatalog, TaskSpaceCatalog, TaskSpaceLedger
from .definitions import (
    AGENT_ID_PATTERN,
    DEFAULT_TTL_SECONDS,
    MAX_TTL_SECONDS,
    STEP_ID_PATTERN,
    TASK_TYPE_ID_PATTERN,
    TaskLimits,
    TaskSpaceDefinition,
    TaskSpaceStatus,
    TaskSpaceVersion,
    TaskStepKind,
    TaskStepSpec,
    TaskTransition,
    TaskTransitionCondition,
    TaskTypeSpec,
    TaskWorkflow,
)
from .gate import TaskGateDecision, TaskToolGate
from .intake import (
    TaskCandidate,
    TaskClarificationTurn,
    TaskIntake,
    TaskIntakeStatus,
)
from .machine import TaskAdvance, TaskSpaceMachine
from .manager import (
    MAX_LEASE_SECONDS,
    AsyncTaskManager,
    TaskCancelRequest,
    TaskClaimRequest,
    TaskCompleteRequest,
    TaskEnqueueRequest,
    TaskFailRequest,
    TaskHeartbeatRequest,
    TaskLease,
    TaskLeaseLost,
    TaskLeaseRules,
    TaskManager,
    TaskQueueConflict,
    TaskQueueEntry,
    TaskQueueEntryNotFound,
    TaskQueueState,
    TaskQueueStats,
    TaskReclaimRequest,
    TaskRequeueRequest,
)
from .runs import (
    HEX_DIGEST_PATTERN,
    MAX_NOTE_MESSAGE_LENGTH,
    NOTE_CODE_PATTERN,
    TASK_EVENT_PAYLOAD,
    AsyncTaskRunStore,
    TaskArtifactRef,
    TaskCancelledEventPayload,
    TaskCompletedEventPayload,
    TaskCreatedEventPayload,
    TaskEvent,
    TaskEventDraft,
    TaskEventKind,
    TaskEventPayload,
    TaskExecutionManifest,
    TaskExpiredEventPayload,
    TaskFailedEventPayload,
    TaskLimitExceeded,
    TaskModelUsage,
    TaskNoteEventPayload,
    TaskParametersRefinedEventPayload,
    TaskPermissionSnapshot,
    TaskResumedEventPayload,
    TaskRun,
    TaskRunCommit,
    TaskRunConflict,
    TaskRunExpired,
    TaskRunNotFound,
    TaskRunOpen,
    TaskRunState,
    TaskRunStateConflict,
    TaskRunStore,
    TaskSpaceBinding,
    TaskSpaceNotFound,
    TaskSpaceVersionConflict,
    TaskSpaceVersionNotFound,
    TaskSpaceVersionUnavailable,
    TaskStartedEventPayload,
    TaskStepAttemptConflict,
    TaskStepCompletion,
    TaskStepRecord,
    TaskStepRecordDraft,
    TaskStepRecordedEventPayload,
    TaskStepStatus,
    TaskToolCallRecordedEventPayload,
    TaskToolInvocation,
    TaskTypeNotDeclared,
    TaskWait,
    TaskWaitingInputEventPayload,
    TaskWaitKind,
)
from .runtime.base import TaskOpenRequest
from .schema import TaskPayloadSchema
from .store import TaskRunLedger
from .testing import (
    AsyncInMemoryTaskManager,
    AsyncInMemoryTaskRunStore,
    AsyncInMemoryTaskSpaceCatalog,
    InMemoryTaskManager,
    InMemoryTaskRunStore,
    InMemoryTaskSpaceCatalog,
)

_LAZY_RUNTIMES: dict[str, tuple[str, str]] = {
    "TaskSpaceRuntime": (".runtime.sync", "TaskSpaceRuntime"),
    "AsyncTaskSpaceRuntime": (".runtime.async_", "AsyncTaskSpaceRuntime"),
}

__all__ = [
    "AGENT_ID_PATTERN",
    "ANNOTATION_KEY_PATTERN",
    "DEFAULT_TTL_SECONDS",
    "HEX_DIGEST_PATTERN",
    "MAX_ANNOTATION_INTEGER_DIGITS",
    "MAX_ANNOTATION_VALUE_LENGTH",
    "MAX_LEASE_SECONDS",
    "MAX_NOTE_MESSAGE_LENGTH",
    "MAX_RUN_ANNOTATIONS",
    "MAX_RUN_ANNOTATIONS_BYTES",
    "MAX_TTL_SECONDS",
    "NOTE_CODE_PATTERN",
    "STEP_ID_PATTERN",
    "TASK_EVENT_PAYLOAD",
    "TASK_TYPE_ID_PATTERN",
    "AsyncInMemoryTaskManager",
    "AsyncInMemoryTaskRunStore",
    "AsyncInMemoryTaskSpaceCatalog",
    "AsyncTaskManager",
    "AsyncTaskRunStore",
    "AsyncTaskSpaceCatalog",
    "AsyncTaskSpaceRuntime",
    "InMemoryTaskManager",
    "InMemoryTaskRunStore",
    "InMemoryTaskSpaceCatalog",
    "TaskAdvance",
    "TaskArtifactRef",
    "TaskCancelRequest",
    "TaskCancelledEventPayload",
    "TaskCandidate",
    "TaskClarificationTurn",
    "TaskClaimRequest",
    "TaskCompleteRequest",
    "TaskCompletedEventPayload",
    "TaskCreatedEventPayload",
    "TaskEnqueueRequest",
    "TaskEvent",
    "TaskEventDraft",
    "TaskEventKind",
    "TaskEventPayload",
    "TaskExecutionManifest",
    "TaskExpiredEventPayload",
    "TaskFailRequest",
    "TaskFailedEventPayload",
    "TaskGateDecision",
    "TaskHeartbeatRequest",
    "TaskIntake",
    "TaskIntakeStatus",
    "TaskLease",
    "TaskLeaseLost",
    "TaskLeaseRules",
    "TaskLimitExceeded",
    "TaskLimits",
    "TaskManager",
    "TaskModelUsage",
    "TaskNoteEventPayload",
    "TaskOpenRequest",
    "TaskParametersRefinedEventPayload",
    "TaskPayloadSchema",
    "TaskPermissionSnapshot",
    "TaskQueueConflict",
    "TaskQueueEntry",
    "TaskQueueEntryNotFound",
    "TaskQueueState",
    "TaskQueueStats",
    "TaskReclaimRequest",
    "TaskRequeueRequest",
    "TaskResumedEventPayload",
    "TaskRun",
    "TaskRunAnnotations",
    "TaskRunCommit",
    "TaskRunConflict",
    "TaskRunExpired",
    "TaskRunLedger",
    "TaskRunNotFound",
    "TaskRunOpen",
    "TaskRunState",
    "TaskRunStateConflict",
    "TaskRunStore",
    "TaskSpaceBinding",
    "TaskSpaceCatalog",
    "TaskSpaceDefinition",
    "TaskSpaceLedger",
    "TaskSpaceMachine",
    "TaskSpaceModel",
    "TaskSpaceNotFound",
    "TaskSpaceRuntime",
    "TaskSpaceStatus",
    "TaskSpaceVersion",
    "TaskSpaceVersionConflict",
    "TaskSpaceVersionNotFound",
    "TaskSpaceVersionUnavailable",
    "TaskStartedEventPayload",
    "TaskStepAttemptConflict",
    "TaskStepCompletion",
    "TaskStepKind",
    "TaskStepRecord",
    "TaskStepRecordDraft",
    "TaskStepRecordedEventPayload",
    "TaskStepSpec",
    "TaskStepStatus",
    "TaskToolCallRecordedEventPayload",
    "TaskToolGate",
    "TaskToolInvocation",
    "TaskTransition",
    "TaskTransitionCondition",
    "TaskTypeNotDeclared",
    "TaskTypeSpec",
    "TaskWait",
    "TaskWaitKind",
    "TaskWaitingInputEventPayload",
    "TaskWorkflow",
]


def __getattr__(name: str) -> Any:
    """Load a track-specific runtime class only when it is asked for."""
    target = _LAZY_RUNTIMES.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attribute = target
    value = getattr(import_module(module_name, __name__), attribute)
    globals()[name] = value
    return value
