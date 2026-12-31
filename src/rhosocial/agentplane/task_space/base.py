# src/rhosocial/agentplane/task_space/base.py

"""Shared Pydantic base model for task-space contracts.

Task-space contracts use Pydantic's validation and JSON serialisation instead
of hand-written ``to_json`` / ``from_json`` code. Models are frozen, reject
unknown fields and normalise aware timestamps to UTC. ``to_json`` and
``from_json`` are thin aliases over Pydantic's JSON-safe dump and validation.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, TypeVar

from pydantic import BaseModel, ConfigDict, Field, StrictInt, field_validator

from ..assist.serialization import SCHEMA_VERSION

MODEL_T = TypeVar("MODEL_T", bound="TaskSpaceModel")


class TaskSpaceModel(BaseModel):
    """Base for every task-space contract model."""

    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)

    schema_version: StrictInt = Field(default=SCHEMA_VERSION, frozen=True)

    @field_validator("schema_version")
    @classmethod
    def _schema_version_matches(cls, value: int) -> int:
        if value != SCHEMA_VERSION:
            raise ValueError(f"schema_version must be {SCHEMA_VERSION}")
        return value

    @field_validator("*", mode="after")
    @classmethod
    def _normalize_instants(cls, value: Any) -> Any:
        if (
            isinstance(value, datetime)
            and value.tzinfo is not None
            and value.utcoffset() is not None
        ):
            return value.astimezone(timezone.utc)
        return value

    def to_json(self) -> dict[str, Any]:
        """Project this model to JSON-native data."""
        return self.model_dump(mode="json")

    @classmethod
    def from_json(cls: type[MODEL_T], data: Mapping[str, Any]) -> MODEL_T:
        """Validate JSON-native data into this model."""
        return cls.model_validate(data)
