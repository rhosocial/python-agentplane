# src/rhosocial/agentplane/task_space/runtime/base.py

"""Track-neutral inputs for the task-space runtime."""

from __future__ import annotations

from typing import Any

from pydantic import Field, StrictInt, field_validator

from ...errors import ValidationError
from ..base import TaskSpaceModel
from ..definitions import TASK_TYPE_ID_PATTERN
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
    """

    task_type_id: str = Field(pattern=TASK_TYPE_ID_PATTERN)
    subject: str = Field(min_length=1)
    parameters: dict[str, Any] = Field(default_factory=dict)
    user_scopes: tuple[str, ...] = ()
    permission_ttl_seconds: StrictInt | None = Field(default=None, gt=0)
    expected_version: StrictInt | None = Field(default=None, gt=0)
    prompt_template_version: str = ""
    model_id: str = ""
    tool_specs_hash: str = ""
    code_version: str = ""

    @field_validator("user_scopes")
    @classmethod
    def _scopes_are_normalised(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not isinstance(scope, str) or not scope.strip() for scope in value):
            raise ValueError("task open user scopes must be non-empty strings")
        return tuple(sorted(set(value)))

    @classmethod
    def from_intake(
        cls,
        intake: TaskIntake,
        *,
        user_scopes: tuple[str, ...] = (),
        permission_ttl_seconds: int | None = None,
        prompt_template_version: str = "",
        model_id: str = "",
        tool_specs_hash: str = "",
        code_version: str = "",
    ) -> TaskOpenRequest:
        """Build an open request from a ready intake, pinned to its version."""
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
        return cls(
            task_type_id=task_type_id,
            subject=intake.subject,
            parameters=dict(parameters),
            user_scopes=user_scopes,
            permission_ttl_seconds=permission_ttl_seconds,
            expected_version=space_version,
            prompt_template_version=prompt_template_version,
            model_id=model_id,
            tool_specs_hash=tool_specs_hash,
            code_version=code_version,
        )
