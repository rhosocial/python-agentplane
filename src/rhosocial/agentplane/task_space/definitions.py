# src/rhosocial/agentplane/task_space/definitions.py

"""Versioned task-space definitions: task types, workflows and releases.

A task space is the bounded set of task types one agent may execute. Its
definition is a Pydantic model tree: task types carry a parameter schema, a
serialisable workflow graph and the tool/scope envelope the task may use. A
release binds that definition to one immutable version; the catalog owns which
version is active while old versions stay readable for existing runs and replay.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import AwareDatetime, Field, StrictInt, field_validator, model_validator

from ..errors import ValidationError
from .base import TaskSpaceModel
from .schema import TaskPayloadSchema

TASK_TYPE_ID_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
STEP_ID_PATTERN = r"^[a-z0-9][a-z0-9_.-]{0,63}$"
AGENT_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$"

MAX_TTL_SECONDS = 48 * 60 * 60
DEFAULT_TTL_SECONDS = 24 * 60 * 60


class TaskLimits(TaskSpaceModel):
    """Per-task-type bounds; a run may not outlive these."""

    ttl_seconds: StrictInt = Field(default=DEFAULT_TTL_SECONDS, gt=0, le=MAX_TTL_SECONDS)
    max_steps: StrictInt = Field(default=32, gt=0)
    max_tool_calls: StrictInt = Field(default=64, ge=0)


class TaskStepKind(str, Enum):
    """What a workflow step refers to."""

    ACTION = "action"
    TOOL = "tool"
    LLM = "llm"
    HUMAN = "human"


class TaskStepSpec(TaskSpaceModel):
    """One node of a task workflow.

    ``ref_id`` names an existing ``ActionSpec.id`` for an ``action`` step, a
    tool name for a ``tool`` step, a prompt template identifier for an ``llm``
    step or a human-task binding for a ``human`` step. The task space does not
    implement any of them; the application supplies the implementations.
    """

    step_id: str = Field(pattern=STEP_ID_PATTERN)
    kind: TaskStepKind
    ref_id: str = Field(min_length=1)

    @field_validator("ref_id")
    @classmethod
    def _ref_id_is_not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("ref_id must not be blank")
        return value


class TaskTransitionCondition(str, Enum):
    """The step result that selects an outgoing edge."""

    COMPLETED = "completed"
    FAILED = "failed"
    REFUSED = "refused"


class TaskTransition(TaskSpaceModel):
    """One directed edge of the task workflow.

    ``to_step_id`` is ``None`` for a terminal edge: a completed outcome ends
    the run successfully, while a failed or refused outcome ends it as failed.
    """

    from_step_id: str = Field(pattern=STEP_ID_PATTERN)
    condition: TaskTransitionCondition
    to_step_id: str | None = Field(default=None, pattern=STEP_ID_PATTERN)


class TaskWorkflow(TaskSpaceModel):
    """A serialisable directed workflow graph.

    Every step is reachable from ``entry_step_id``; each ``(from, condition)``
    pair has at most one edge. A step with no edge for the observed outcome
    ends the run (completed for ``completed``, failed otherwise).
    """

    entry_step_id: str = Field(pattern=STEP_ID_PATTERN)
    steps: tuple[TaskStepSpec, ...] = Field(min_length=1)
    transitions: tuple[TaskTransition, ...] = ()

    @model_validator(mode="after")
    def _graph_is_valid(self) -> TaskWorkflow:
        by_id = {step.step_id: step for step in self.steps}
        if len(by_id) != len(self.steps):
            raise ValueError("task workflow step ids must be unique")
        if self.entry_step_id not in by_id:
            raise ValueError("task workflow entry_step_id must name a declared step")
        seen: set[tuple[str, TaskTransitionCondition]] = set()
        adjacency: dict[str, list[str]] = {step_id: [] for step_id in by_id}
        for transition in self.transitions:
            if transition.from_step_id not in by_id:
                raise ValueError(
                    f"task transition source {transition.from_step_id!r} is not a step"
                )
            if transition.to_step_id is not None and transition.to_step_id not in by_id:
                raise ValueError(f"task transition target {transition.to_step_id!r} is not a step")
            key = (transition.from_step_id, transition.condition)
            if key in seen:
                raise ValueError(f"duplicate edge for {key[0]!r} on {key[1].value!r}")
            seen.add(key)
            if transition.to_step_id is not None:
                adjacency[transition.from_step_id].append(transition.to_step_id)
        reachable = {self.entry_step_id}
        pending = [self.entry_step_id]
        while pending:
            current = pending.pop()
            for target in adjacency[current]:
                if target not in reachable:
                    reachable.add(target)
                    pending.append(target)
        unreachable = sorted(set(by_id) - reachable)
        if unreachable:
            raise ValueError(f"task workflow has unreachable steps: {unreachable}")
        return self

    def step(self, step_id: str) -> TaskStepSpec | None:
        return next((step for step in self.steps if step.step_id == step_id), None)

    def transition(
        self, from_step_id: str, condition: TaskTransitionCondition
    ) -> TaskTransition | None:
        return next(
            (
                item
                for item in self.transitions
                if item.from_step_id == from_step_id and item.condition is condition
            ),
            None,
        )


class TaskTypeSpec(TaskSpaceModel):
    """One task type: parameters, workflow, tool/scope envelope and limits.

    ``parameter_schema`` must be a closed object schema (``type: object`` with
    ``additionalProperties: false``), so a model cannot add fields that the
    task type never declared. A step referencing a tool requires that tool to
    be listed in ``allowed_tools``.

    A reusable task template declares which parameter properties a caller may
    override: ``variable_slots`` names them and every name must exist in
    ``parameter_schema``'s properties. ``catalog_version`` identifies the
    template catalog revision the task type was published from; it is opaque
    to the framework and never a substitute for ``content_hash``.
    """

    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    description: str = Field(min_length=1)
    parameter_schema: dict[str, Any]
    workflow: TaskWorkflow
    allowed_tools: tuple[str, ...] = ()
    allowed_scopes: tuple[str, ...] = ()
    output_schema: dict[str, Any] = Field(default_factory=dict)
    limits: TaskLimits = Field(default_factory=TaskLimits)
    catalog_version: str = ""
    variable_slots: tuple[str, ...] = ()

    @field_validator("allowed_tools", "allowed_scopes")
    @classmethod
    def _unique_non_blank(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("allowed tool and scope names must not be blank")
        if len(set(value)) != len(value):
            raise ValueError("allowed tool and scope names must be unique")
        return value

    @field_validator("catalog_version")
    @classmethod
    def _catalog_version_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("catalog_version must not be blank when given")
        return value

    @field_validator("variable_slots")
    @classmethod
    def _variable_slots_are_distinct(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(item, str) or not item.strip() for item in value):
            raise ValueError("task variable slot names must be non-empty strings")
        if len(set(value)) != len(value):
            raise ValueError("task variable slot names must be unique")
        return value

    def declared_overrides(self, overrides: Mapping[str, Any]) -> dict[str, Any]:
        """Limit caller overrides to the declared ``variable_slots``.

        An override of a property the task type does not declare as a variable
        slot is refused: a template may vary only the parts it published as
        variable, never the rest of its closed parameter schema.
        """
        declared = set(self.variable_slots)
        unknown = sorted(name for name in overrides if name not in declared)
        if unknown:
            raise ValidationError(
                "task override names an undeclared variable slot",
                details={
                    "task_type_id": self.task_type_id,
                    "undeclared_slots": unknown,
                    "variable_slots": list(self.variable_slots),
                },
            )
        return {name: overrides[name] for name in overrides}

    @model_validator(mode="after")
    def _schema_and_tools_are_consistent(self) -> TaskTypeSpec:
        try:
            TaskPayloadSchema(
                self.parameter_schema,
                closed_object=True,
                where="task parameter_schema",
            )
        except ValidationError as exc:
            raise ValueError(str(exc)) from exc
        properties = self.parameter_schema.get("properties")
        declared = set(properties) if isinstance(properties, Mapping) else set()
        undeclared = sorted(name for name in self.variable_slots if name not in declared)
        if undeclared:
            raise ValueError(
                f"task variable slots are not parameter schema properties: {undeclared}"
            )
        output = self.output_schema
        if output:
            if output.get("type") != "object":
                raise ValueError("output_schema must declare type 'object'")
            try:
                TaskPayloadSchema(output, where="task output_schema")
            except ValidationError as exc:
                raise ValueError(str(exc)) from exc
        tools = set(self.allowed_tools)
        for step in self.workflow.steps:
            if step.kind is TaskStepKind.TOOL and step.ref_id not in tools:
                raise ValueError(
                    f"workflow step {step.step_id!r} uses undeclared tool {step.ref_id!r}"
                )
        return self


class TaskSpaceDefinition(TaskSpaceModel):
    """One agent's complete task-space content before version assignment."""

    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    task_types: tuple[TaskTypeSpec, ...] = Field(min_length=1)
    title: str = ""

    @model_validator(mode="after")
    def _task_types_are_unique(self) -> TaskSpaceDefinition:
        ids = [item.task_type_id for item in self.task_types]
        if len(set(ids)) != len(ids):
            raise ValueError("task_space task_type_id values must be unique")
        return self

    def find_task_type(self, task_type_id: str) -> TaskTypeSpec | None:
        return next(
            (item for item in self.task_types if item.task_type_id == task_type_id),
            None,
        )

    @property
    def content_hash(self) -> str:
        """The stable digest of this definition's complete JSON form."""
        canonical = json.dumps(
            self.model_dump(mode="json"),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class TaskSpaceStatus(str, Enum):
    """Lifecycle of one task-space version."""

    DRAFT = "draft"
    VALIDATED = "validated"
    ACTIVE = "active"
    DEPRECATED = "deprecated"
    RETIRED = "retired"

    def can_move_to(self, target: TaskSpaceStatus) -> bool:
        return target in TaskSpaceStatus.transitions()[self]

    @classmethod
    def transitions(cls) -> dict[TaskSpaceStatus, frozenset[TaskSpaceStatus]]:
        return {
            cls.DRAFT: frozenset({cls.VALIDATED, cls.RETIRED}),
            cls.VALIDATED: frozenset({cls.ACTIVE, cls.RETIRED}),
            cls.ACTIVE: frozenset({cls.DEPRECATED, cls.RETIRED}),
            cls.DEPRECATED: frozenset({cls.RETIRED}),
            cls.RETIRED: frozenset(),
        }

    @property
    def accepts_new_runs(self) -> bool:
        return self is TaskSpaceStatus.ACTIVE

    @property
    def accepts_progress(self) -> bool:
        return self in (TaskSpaceStatus.ACTIVE, TaskSpaceStatus.DEPRECATED)

    @property
    def terminal(self) -> bool:
        return self is TaskSpaceStatus.RETIRED


class TaskSpaceVersion(TaskSpaceModel):
    """An immutable task-space content release plus its lifecycle status.

    ``content_hash`` is derived from the definition, never supplied by the
    caller. A run binds ``(agent_id, version, content_hash)``; status changes
    never rewrite the definition or its hash.
    """

    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    version: StrictInt = Field(gt=0)
    definition: TaskSpaceDefinition
    status: TaskSpaceStatus = TaskSpaceStatus.DRAFT
    created_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    updated_at: AwareDatetime | None = None
    activated_at: AwareDatetime | None = None
    deprecated_at: AwareDatetime | None = None
    retired_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _version_matches_definition(self) -> TaskSpaceVersion:
        if self.definition.agent_id != self.agent_id:
            raise ValueError("agent_id must match the definition agent_id")
        updated = self.updated_at or self.created_at
        if updated < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        for name in ("activated_at", "deprecated_at", "retired_at"):
            instant = getattr(self, name)
            if instant is not None and instant < self.created_at:
                raise ValueError(f"{name} must not precede created_at")
        if self.updated_at is None:
            object.__setattr__(self, "updated_at", self.created_at)
        return self

    @property
    def content_hash(self) -> str:
        return self.definition.content_hash

    @property
    def accepts_new_runs(self) -> bool:
        return self.status.accepts_new_runs

    @property
    def accepts_progress(self) -> bool:
        return self.status.accepts_progress
