# src/rhosocial/agentplane/task_space/gate.py

"""The runtime permission gate for tool calls inside a task space.

Effective permission is the intersection of three independent authorities:

* the application's ``ToolRegistry`` (system capability and its authorizer),
* the user's scopes on this request, and
* the task type's declared tool list and scope envelope.

The gate never trusts the model's claim that a tool is needed. Every call is
re-decided outside the model, against the run's immutable version binding.
"""

from __future__ import annotations

from datetime import datetime

from pydantic import StrictBool, field_validator, model_validator

from ..assist.tools.contracts import ToolRegistry
from ..assist.turns import IsoInstant
from ..errors import ValidationError
from .base import TaskSpaceModel
from .definitions import TaskSpaceVersion
from .runs import TaskRun, TaskRunState


class TaskGateDecision(TaskSpaceModel):
    """The gate's typed answer, with a short auditable reason on refusal."""

    allowed: StrictBool
    reason: str = ""
    effective_scopes: tuple[str, ...] = ()

    @field_validator("effective_scopes")
    @classmethod
    def _scopes_are_sorted_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(scope, str) or not scope for scope in value):
            raise ValueError("effective scopes must be non-empty strings")
        if len(set(value)) != len(value):
            raise ValueError("effective scopes must be unique")
        return tuple(sorted(value))

    @model_validator(mode="after")
    def _refusal_has_reason(self) -> TaskGateDecision:
        if not self.allowed and not self.reason:
            raise ValueError("a refused task gate decision needs a reason")
        return self

    @property
    def refused(self) -> bool:
        return not self.allowed


class TaskToolGate:
    """Decides whether one tool call is inside the bound task space."""

    def __init__(self, version: TaskSpaceVersion, registry: ToolRegistry) -> None:
        if not isinstance(version, TaskSpaceVersion):
            raise ValidationError("task tool gate needs a TaskSpaceVersion")
        if not isinstance(registry, ToolRegistry):
            raise ValidationError("task tool gate needs a ToolRegistry")
        self._version = version
        self._registry = registry

    @property
    def version(self) -> TaskSpaceVersion:
        return self._version

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    def check(
        self,
        run: TaskRun,
        *,
        tool_name: str,
        now: datetime,
        user_scopes: frozenset[str] | None = None,
    ) -> TaskGateDecision:
        """Decide one tool call against the snapshot and the live scopes.

        With no ``user_scopes`` the run's permission snapshot is the user's
        authority. A live set supplied by an interactive entry point narrows
        the snapshot by intersection; it can never widen it.
        """
        if not isinstance(run, TaskRun):
            raise ValidationError(f"task tool gate expects TaskRun, got {run!r}")
        if not isinstance(tool_name, str) or not tool_name or not tool_name.strip():
            raise ValidationError("task tool gate tool_name must be non-empty text")
        instant = IsoInstant.normalize(now, where="task tool gate at")
        snapshot_scopes = frozenset(run.permissions.scopes)
        if user_scopes is None:
            scopes = snapshot_scopes
        else:
            live = frozenset(user_scopes)
            if any(not isinstance(scope, str) or not scope.strip() for scope in live):
                raise ValidationError("task tool gate user scopes must contain non-empty strings")
            scopes = snapshot_scopes & live
        if (
            run.agent_id != self._version.agent_id
            or run.space_version != self._version.version
            or run.content_hash != self._version.content_hash
        ):
            return TaskGateDecision(
                allowed=False,
                reason="task run is not bound to this task space version",
            )
        if not self._version.accepts_progress:
            return TaskGateDecision(
                allowed=False,
                reason=f"task space version is {self._version.status.value}",
            )
        if run.state is not TaskRunState.RUNNING:
            return TaskGateDecision(
                allowed=False,
                reason=f"task run state {run.state.value} does not accept tool calls",
            )
        if instant >= run.expires_at:
            return TaskGateDecision(allowed=False, reason="task run has expired")
        if instant >= run.permissions.expires_at:
            return TaskGateDecision(allowed=False, reason="task permission snapshot has expired")
        task_type = self._version.definition.find_task_type(run.task_type_id)
        if task_type is None:
            return TaskGateDecision(
                allowed=False,
                reason="task type is not declared by the task space version",
            )
        effective = scopes & frozenset(task_type.allowed_scopes)
        if run.tool_calls >= task_type.limits.max_tool_calls:
            return TaskGateDecision(
                allowed=False,
                reason="task tool-call limit is exhausted",
                effective_scopes=tuple(effective),
            )
        if tool_name not in task_type.allowed_tools:
            return TaskGateDecision(
                allowed=False,
                reason="tool is not allowed by the task type",
                effective_scopes=tuple(effective),
            )
        spec = self._registry.spec(tool_name)
        if spec is None:
            return TaskGateDecision(
                allowed=False,
                reason="tool is not declared in the tool registry",
                effective_scopes=tuple(effective),
            )
        required_scope = spec.required_scope
        if required_scope is not None and required_scope not in task_type.allowed_scopes:
            return TaskGateDecision(
                allowed=False,
                reason="tool scope is not allowed by the task type",
                effective_scopes=tuple(effective),
            )
        if required_scope is not None and required_scope not in scopes:
            return TaskGateDecision(
                allowed=False,
                reason="user lacks the tool's required scope",
                effective_scopes=tuple(effective),
            )
        if not self._registry.permits(tool_name, subject=run.subject, scopes=effective):
            return TaskGateDecision(
                allowed=False,
                reason="system or user policy does not permit the tool",
                effective_scopes=tuple(effective),
            )
        return TaskGateDecision(allowed=True, effective_scopes=tuple(effective))
