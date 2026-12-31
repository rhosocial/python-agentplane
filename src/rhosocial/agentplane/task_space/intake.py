# src/rhosocial/agentplane/task_space/intake.py

"""Task intake: from a free-form prompt to a validated, opened task run.

A prompt is not a task definition. The application asks a model to extract a
``TaskCandidate`` (which task type, which parameters, what is missing); this
module validates that candidate against the active version's closed parameter
schema and keeps the whole clarification conversation in a ``TaskIntake``
record so the task can be replayed from the first sentence the user typed.

``TaskIntake`` is a pure contract with validated, I/O-free transitions. Its
persistence belongs to the consuming application, next to the ``assist``
session that holds the raw conversation messages.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4

from pydantic import AwareDatetime, Field, StrictInt, field_validator, model_validator

from ..assist.turns import IsoInstant
from ..errors import ValidationError
from .annotations import TaskRunAnnotations
from .base import TaskSpaceModel
from .definitions import (
    AGENT_ID_PATTERN,
    TASK_TYPE_ID_PATTERN,
    TaskSpaceVersion,
)
from .runs import (
    HEX_DIGEST_PATTERN,
    TaskRun,
    TaskSpaceVersionUnavailable,
    TaskTypeNotDeclared,
)
from .schema import TaskPayloadSchema


class TaskCandidate(TaskSpaceModel):
    """Structured extraction of a free-form prompt (a model's proposal).

    The candidate is never trusted as a task definition: it only proposes a
    declared task type and parameter values. ``missing`` and ``ambiguous`` are
    the model's signal that clarification is still needed; ``questions`` are
    the questions it proposes to ask the user.

    When the prompt reuses a published template, the candidate also proposes
    ``template_id`` and the ``prepared_ref`` of a prepared artifact. Its
    ``overrides`` may only name declared ``variable_slots`` and may hold JSON
    scalars; the task type decides which of them are accepted.
    """

    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    parameters: dict[str, Any] = Field(default_factory=dict)
    missing: tuple[str, ...] = ()
    ambiguous: bool = False
    questions: tuple[str, ...] = ()
    template_id: str = ""
    prepared_ref: str = ""
    overrides: Mapping[str, Any] = Field(default_factory=dict)

    @field_validator("missing", "questions")
    @classmethod
    def _no_blank_items(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("candidate clarification text must not be blank")
        return value

    @field_validator("template_id", "prepared_ref")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("candidate template identifiers must not be blank when given")
        return value

    @field_validator("overrides")
    @classmethod
    def _overrides_are_json_scalars(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        for name, item in value.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("candidate override names must be non-empty strings")
            if item is not None and not isinstance(item, (str, int, float, bool)):
                raise ValueError(f"candidate override {name!r} must hold a JSON scalar")
        return value

    @property
    def ready(self) -> bool:
        return not self.ambiguous and not self.missing and not self.questions


class TaskClarificationTurn(TaskSpaceModel):
    """One clarification question and, once answered, its answer."""

    question: str = Field(min_length=1)
    asked_at: AwareDatetime
    answer: str | None = Field(default=None, min_length=1)
    answered_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def _answer_is_consistent(self) -> TaskClarificationTurn:
        if (self.answer is None) != (self.answered_at is None):
            raise ValueError("a clarification answer and its answered_at are given together")
        if self.answered_at is not None and self.answered_at < self.asked_at:
            raise ValueError("answered_at must not precede asked_at")
        return self

    @property
    def pending(self) -> bool:
        return self.answer is None


class TaskIntakeStatus(str, Enum):
    """Where a task intake is between the first prompt and its opened run."""

    COLLECTING = "collecting"
    READY = "ready"
    OPENED = "opened"
    ABANDONED = "abandoned"


class TaskIntake(TaskSpaceModel):
    """The prompt, its clarifications and the validated task it became.

    ``collecting`` intakes are still clarifying; ``ready`` intakes have
    validated parameters bound to one task-space version; ``opened`` intakes
    name the run created from them; ``abandoned`` intakes were dropped before
    opening. Only ``ready`` intakes carry task parameters, and only ``opened``
    intakes carry a ``run_id``.

    A ready intake also pins ``template_id``, ``prepared_ref`` and the accepted
    ``overrides``, so the run it opens is reproducible from the same template
    and the same prepared artifact. ``annotations`` are the application's own
    run fields: the intake carries them from the prompt to the opened run, and
    the run's annotations must still match when it is attached.
    """

    intake_id: UUID = Field(default_factory=uuid4)
    agent_id: str = Field(pattern=AGENT_ID_PATTERN)
    subject: str = Field(min_length=1)
    prompt: str = Field(min_length=1)
    session_ref: str = ""
    status: TaskIntakeStatus = TaskIntakeStatus.COLLECTING
    candidate: TaskCandidate | None = None
    clarifications: tuple[TaskClarificationTurn, ...] = ()
    space_version: StrictInt | None = Field(default=None, gt=0)
    content_hash: str | None = Field(default=None, pattern=HEX_DIGEST_PATTERN)
    task_type_id: str | None = Field(default=None, pattern=TASK_TYPE_ID_PATTERN)
    parameters: dict[str, Any] | None = None
    annotations: TaskRunAnnotations = Field(default_factory=TaskRunAnnotations)
    template_id: str = ""
    prepared_ref: str = ""
    overrides: Mapping[str, Any] = Field(default_factory=dict)
    run_id: UUID | None = None
    created_at: AwareDatetime
    updated_at: AwareDatetime

    @field_validator("template_id", "prepared_ref")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("intake template identifiers must not be blank when given")
        return value

    @field_validator("overrides")
    @classmethod
    def _overrides_are_json_scalars(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        for name, item in value.items():
            if not isinstance(name, str) or not name.strip():
                raise ValueError("intake override names must be non-empty strings")
            if item is not None and not isinstance(item, (str, int, float, bool)):
                raise ValueError(f"intake override {name!r} must hold a JSON scalar")
        return value

    @model_validator(mode="after")
    def _intake_is_consistent(self) -> TaskIntake:
        if self.updated_at < self.created_at:
            raise ValueError("updated_at must not precede created_at")
        pending = [turn for turn in self.clarifications if turn.pending]
        if len(pending) > 1:
            raise ValueError("a task intake has at most one unanswered clarification")
        if pending and self.status is not TaskIntakeStatus.COLLECTING:
            raise ValueError("an unanswered clarification requires collecting status")
        bound = (
            self.space_version is not None
            and self.content_hash is not None
            and self.task_type_id is not None
            and self.parameters is not None
        )
        if self.status in (TaskIntakeStatus.READY, TaskIntakeStatus.OPENED):
            if not bound:
                raise ValueError(
                    "a ready task intake must carry validated parameters and a version binding"
                )
        elif bound and self.status is not TaskIntakeStatus.ABANDONED:
            raise ValueError("only a ready or opened task intake carries task parameters")
        if self.overrides:
            if self.parameters is None:
                raise ValueError("variable overrides require validated task parameters")
            missing = [name for name in self.overrides if name not in self.parameters]
            if missing:
                raise ValueError(f"variable overrides are absent from the parameters: {missing}")
        if self.status is TaskIntakeStatus.OPENED:
            if self.run_id is None:
                raise ValueError("an opened task intake must carry its run_id")
        elif self.run_id is not None:
            raise ValueError("only an opened task intake carries run_id")
        return self

    @classmethod
    def start(
        cls,
        *,
        agent_id: str,
        subject: str,
        prompt: str,
        created_at: datetime,
        session_ref: str = "",
        annotations: TaskRunAnnotations | None = None,
    ) -> TaskIntake:
        """Open a collecting intake for one user prompt."""
        instant = IsoInstant.normalize(created_at, where="task intake created_at")
        return cls(
            agent_id=agent_id,
            subject=subject,
            prompt=prompt,
            session_ref=session_ref,
            annotations=annotations if annotations is not None else TaskRunAnnotations(),
            created_at=instant,
            updated_at=instant,
        )

    def ask(self, question: str, *, at: datetime) -> TaskIntake:
        """Append one unanswered clarification question."""
        self._require_collecting("ask a clarification")
        if any(turn.pending for turn in self.clarifications):
            raise ValidationError("task intake already has an unanswered clarification")
        instant = self._instant(at, "task intake question at")
        turn = TaskClarificationTurn(question=question, asked_at=instant)
        return self._evolve(clarifications=(*self.clarifications, turn), updated_at=instant)

    def answer(self, answer: str, *, at: datetime) -> TaskIntake:
        """Record the user's answer to the last clarification question."""
        self._require_collecting("record a clarification answer")
        if not self.clarifications or not self.clarifications[-1].pending:
            raise ValidationError("task intake has no unanswered clarification")
        instant = self._instant(at, "task intake answer at")
        last = self.clarifications[-1]
        answered = TaskClarificationTurn.model_validate(
            {**last.model_dump(), "answer": answer, "answered_at": instant}
        )
        turns = (*self.clarifications[:-1], answered)
        return self._evolve(clarifications=turns, updated_at=instant)

    def submit(
        self,
        candidate: TaskCandidate,
        *,
        version: TaskSpaceVersion,
        at: datetime,
    ) -> TaskIntake:
        """Validate an extraction candidate against the active version."""
        self._require_collecting("submit a candidate")
        if any(turn.pending for turn in self.clarifications):
            raise ValidationError("task intake still has an unanswered clarification")
        if not isinstance(candidate, TaskCandidate):
            raise ValidationError(f"task intake submits TaskCandidate, got {candidate!r}")
        if not isinstance(version, TaskSpaceVersion):
            raise ValidationError(
                f"task intake validates against TaskSpaceVersion, got {version!r}"
            )
        if version.agent_id != self.agent_id:
            raise ValidationError("task intake candidate version belongs to a different agent")
        if not version.accepts_new_runs:
            raise TaskSpaceVersionUnavailable(
                f"task space version {version.version} is {version.status.value} "
                "and accepts no new runs",
                details={"agent_id": self.agent_id, "version": version.version},
            )
        if not candidate.ready:
            raise ValidationError(
                "candidate is not ready; ask the clarification questions first",
                details={"missing": list(candidate.missing), "ambiguous": candidate.ambiguous},
            )
        task_type = version.definition.find_task_type(candidate.task_type_id)
        if task_type is None:
            raise TaskTypeNotDeclared(self.agent_id, version.version, candidate.task_type_id)
        overrides = task_type.declared_overrides(candidate.overrides)
        merged = {**dict(candidate.parameters), **overrides}
        parameters = TaskPayloadSchema(
            task_type.parameter_schema,
            closed_object=True,
            where="task parameter_schema",
        ).validate(merged, where="task parameters")
        instant = self._instant(at, "task intake submit at")
        return self._evolve(
            candidate=candidate,
            status=TaskIntakeStatus.READY,
            space_version=version.version,
            content_hash=version.content_hash,
            task_type_id=task_type.task_type_id,
            parameters=parameters,
            template_id=candidate.template_id,
            prepared_ref=candidate.prepared_ref,
            overrides=overrides,
            updated_at=instant,
        )

    def attach_run(self, run: TaskRun, *, at: datetime) -> TaskIntake:
        """Bind the run opened from this ready intake."""
        if self.status is not TaskIntakeStatus.READY:
            raise ValidationError("only a ready task intake can attach a run")
        if not isinstance(run, TaskRun):
            raise ValidationError(f"task intake attaches TaskRun, got {run!r}")
        if run.agent_id != self.agent_id or run.subject != self.subject:
            raise ValidationError("task run does not belong to this intake's agent and subject")
        if (
            run.space_version != self.space_version
            or run.content_hash != self.content_hash
            or run.task_type_id != self.task_type_id
            or run.template_id != self.template_id
            or run.prepared_ref != self.prepared_ref
            or run.parameters != self.parameters
            or run.annotations != self.annotations
        ):
            raise ValidationError(
                "task run is not bound to the intake's version, template, parameters "
                "and annotations"
            )
        instant = self._instant(at, "task intake attach at")
        return self._evolve(
            status=TaskIntakeStatus.OPENED,
            run_id=run.run_id,
            updated_at=instant,
        )

    def abandon(self, *, at: datetime) -> TaskIntake:
        """Drop an intake before a run was opened."""
        if self.status not in (TaskIntakeStatus.COLLECTING, TaskIntakeStatus.READY):
            raise ValidationError(f"task intake in status {self.status.value} cannot be abandoned")
        instant = self._instant(at, "task intake abandon at")
        return self._evolve(status=TaskIntakeStatus.ABANDONED, updated_at=instant)

    def _require_collecting(self, operation: str) -> None:
        if self.status is not TaskIntakeStatus.COLLECTING:
            raise ValidationError(
                f"task intake in status {self.status.value} cannot {operation}",
                details={"intake_id": str(self.intake_id), "status": self.status.value},
            )

    def _instant(self, at: datetime, where: str) -> datetime:
        instant = IsoInstant.normalize(at, where=where)
        if instant < self.updated_at:
            raise ValidationError(
                f"{where} must not precede the task intake update",
                details={"intake_id": str(self.intake_id)},
            )
        return instant

    def _evolve(self, **changes: Any) -> TaskIntake:
        return TaskIntake.model_validate({**self.model_dump(), **changes})
