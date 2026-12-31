# src/rhosocial/agentplane/task_space/runtime/base.py

"""Track-neutral inputs for the task-space runtime."""

from __future__ import annotations

from typing import Any

from pydantic import Field, StrictBool, StrictInt, field_validator

from ...errors import ValidationError
from ..annotations import TaskRunAnnotations
from ..base import TaskSpaceModel
from ..definitions import TASK_TYPE_ID_PATTERN, TaskTypeSpec
from ..intake import TaskIntake, TaskIntakeStatus


class TaskOpenRequest(TaskSpaceModel):
    """The application's request to open a new run on the active version.

    The runtime always resolves the active version for its agent. A caller
    cannot select an old, draft or retired version for a new run; when
    ``expected_version`` is given the open is refused if the active version has
    changed since the request was prepared (for example between intake
    validation and open).

    ``user_scopes`` are the subject's scopes captured into the run's permission
    snapshot. ``permission_ttl_seconds`` can shorten the snapshot lifetime below
    the task type's TTL.

    ``template_id`` and ``prepared_ref`` pin the published template and the
    prepared artifact the run executes from; ``template_hash`` digests the
    template content and ``prepared_reused`` records that an existing
    preparation was reused. The run and its execution manifest keep all four.

    ``annotations`` are the application's own run fields. They are typed and
    bounded, the framework never reads them, and the run keeps them unchanged
    for its whole life: they are part of the run's immutable binding.
    """

    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    subject: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    annotations: TaskRunAnnotations = Field(default_factory=TaskRunAnnotations)
    user_scopes: tuple[str, ...] = ()
    permission_ttl_seconds: StrictInt | None = Field(default=None, gt=0)
    expected_version: StrictInt | None = Field(default=None, gt=0)
    prompt_template_version: str = ""
    model_id: str = ""
    tool_specs_hash: str = ""
    code_version: str = ""
    template_id: str = ""
    prepared_ref: str = ""
    template_hash: str = ""
    prepared_reused: StrictBool = False

    @field_validator("user_scopes")
    @classmethod
    def _scopes_are_normalised(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(scope, str) or not scope.strip() for scope in value):
            raise ValueError("task open user scopes must be non-empty strings")
        return tuple(sorted(set(value)))

    @field_validator("template_id", "prepared_ref", "template_hash")
    @classmethod
    def _template_text_is_not_blank(cls, value: str) -> str:
        if value and not value.strip():
            raise ValueError("task open template identifiers must not be blank when given")
        return value

    @classmethod
    def from_intake(
        cls,
        intake: TaskIntake,
        *,
        task_type: TaskTypeSpec | None = None,
        user_scopes: tuple[str, ...] = (),
        permission_ttl_seconds: int | None = None,
        prompt_template_version: str = "",
        model_id: str = "",
        tool_specs_hash: str = "",
        code_version: str = "",
        template_hash: str = "",
        prepared_reused: bool = False,
        annotations: TaskRunAnnotations | None = None,
    ) -> TaskOpenRequest:
        """Build an open request from a ready intake, pinned to its version.

        ``task_type`` supplies the declared ``variable_slots`` used to accept
        the intake's overrides; it is required only when the intake carries
        overrides, so an override of an undeclared slot is refused instead of
        silently dropped.

        ``annotations`` defaults to the intake's own, so the run the request
        opens carries exactly the fields the intake pinned and
        :meth:`TaskIntake.attach_run` accepts it.
        """
        if not isinstance(intake, TaskIntake):
            raise ValidationError(f"task open request needs TaskIntake, got {intake!r}")
        if intake.status is not TaskIntakeStatus.READY:
            raise ValidationError(
                "task open request needs a ready task intake",
                details={"intake_id": str(intake.intake_id), "status": intake.status.value},
            )
        task_type_id = intake.task_type_id
        parameters = intake.parameters
        space_version = intake.space_version
        if task_type_id is None or parameters is None or space_version is None:
            raise ValidationError("task intake has no validated parameters")
        overrides = cls._declared_overrides(intake, task_type)
        return cls(
            task_type_id=task_type_id,
            subject=intake.subject,
            parameters={**dict(parameters), **overrides},
            annotations=annotations if annotations is not None else intake.annotations,
            template_id=intake.template_id,
            prepared_ref=intake.prepared_ref,
            template_hash=template_hash,
            prepared_reused=prepared_reused,
            user_scopes=user_scopes,
            permission_ttl_seconds=permission_ttl_seconds,
            expected_version=space_version,
            prompt_template_version=prompt_template_version,
            model_id=model_id,
            tool_specs_hash=tool_specs_hash,
            code_version=code_version,
        )

    @staticmethod
    def _declared_overrides(
        intake: TaskIntake,
        task_type: TaskTypeSpec | None,
    ) -> dict[str, Any]:
        if not intake.overrides:
            return {}
        if task_type is None:
            raise ValidationError(
                "task open request needs the task type that declares the variable slots",
                details={"intake_id": str(intake.intake_id)},
            )
        if task_type.task_type_id != intake.task_type_id:
            raise ValidationError(
                "task open request task type does not match the intake's task type",
                details={
                    "intake_task_type_id": intake.task_type_id,
                    "task_type_id": task_type.task_type_id,
                },
            )
        return task_type.declared_overrides(intake.overrides)
