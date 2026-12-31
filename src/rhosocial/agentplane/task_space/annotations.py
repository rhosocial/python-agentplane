# src/rhosocial/agentplane/task_space/annotations.py

"""Application-owned run annotations: one bounded, opaque scalars container.

A task run belongs to an application, and an application almost always needs to
remember a little of its own context next to the run: which project the run
serves, which external identifier it maps to, which prepared artifact it reuses.
The framework must not know those names -- it never interprets, filters or
authorises on them -- so it offers one typed place to keep them instead of
letting every application pour its own dictionary into ``parameters``.

``TaskRunAnnotations`` is that place. It is a *value*, not a schema:

* **JSON scalars only.** ``str``, ``int``, ``float``, ``bool`` and ``None``.
  No lists, no objects, no ``str()`` of arbitrary values: what the caller
  stores is exactly what comes back out, and an annotation can never smuggle a
  structured payload past the typed contracts around it.
* **Bounded.** At most :data:`MAX_RUN_ANNOTATIONS` entries, ASCII keys of at
  most 64 characters matching :data:`ANNOTATION_KEY_PATTERN`, string values of
  at most :data:`MAX_ANNOTATION_VALUE_LENGTH` characters, integers that fit
  :data:`MAX_ANNOTATION_INTEGER_DIGITS` decimal digits, finite floats, and a
  whole container whose canonical JSON text stays within
  :data:`MAX_RUN_ANNOTATIONS_BYTES` bytes. Every bound is checked by the model,
  so a store never has to re-validate what it reads.
* **Frozen with the run.** Annotations are declared at open and are part of the
  run's immutable binding: a commit that changes them is refused exactly like a
  change to ``content_hash`` or ``template_id``. An application that needs to
  record something that happened later records an event
  (:attr:`~rhosocial.agentplane.task_space.runs.TaskEventKind.NOTE`), not a
  mutated annotation.

Because the container validates on construction, reading a run from a store
needs no second validation step: ``run.annotations.values`` is already typed,
bounded and JSON-safe. The empty default keeps every existing caller -- and
every stored run written before this container existed -- working unchanged.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from typing import Any

import pydantic
from pydantic import Field, field_validator, model_validator

from ..errors import ValidationError
from .base import TaskSpaceModel

#: The most entries one container may hold.
MAX_RUN_ANNOTATIONS = 32

#: An annotation key: ASCII, starts with a letter, at most 64 characters.
ANNOTATION_KEY_PATTERN = r"^[A-Za-z][A-Za-z0-9_.:-]{0,63}$"

#: The longest string value one annotation may hold, in characters.
MAX_ANNOTATION_VALUE_LENGTH = 1024

#: The most decimal digits an integer annotation may have (64-bit safe).
MAX_ANNOTATION_INTEGER_DIGITS = 18

#: The largest canonical JSON text one container may serialise to, in bytes.
MAX_RUN_ANNOTATIONS_BYTES = 8192


class TaskRunAnnotations(TaskSpaceModel):
    """The application's own run fields, validated and bounded.

    The framework treats the content as opaque: it never interprets a key, never
    derives authority from a value and never decides anything on either. What it
    does guarantee is the shape -- scalars only, bounded size, canonical text
    that a database column or a message can carry unchanged.
    """

    values: Mapping[str, Any] = Field(default_factory=dict)

    @field_validator("values")
    @classmethod
    def _values_are_bounded_scalars(cls, value: Mapping[str, Any]) -> Mapping[str, Any]:
        if not isinstance(value, Mapping):
            raise ValueError("task run annotations must be a mapping of keys to JSON scalars")
        if len(value) > MAX_RUN_ANNOTATIONS:
            raise ValueError(
                f"task run annotations hold at most {MAX_RUN_ANNOTATIONS} entries, "
                f"got {len(value)}"
            )
        for name, item in value.items():
            if not isinstance(name, str) or re.fullmatch(ANNOTATION_KEY_PATTERN, name) is None:
                raise ValueError(
                    "task run annotation keys must be ASCII, start with a letter and be "
                    "at most 64 characters (letters, digits, '_', '.', ':' and '-')"
                )
            cls._ensure_scalar(name, item)
        return dict(value)

    @staticmethod
    def _ensure_scalar(name: str, item: Any) -> None:
        """Accept one JSON scalar; refuse containers and anything coerced."""
        if item is None:
            return
        if isinstance(item, bool):
            return
        if isinstance(item, str):
            if len(item) > MAX_ANNOTATION_VALUE_LENGTH:
                raise ValueError(
                    f"task run annotation {name!r} is longer than "
                    f"{MAX_ANNOTATION_VALUE_LENGTH} characters"
                )
            return
        if isinstance(item, int):
            if not -(10**MAX_ANNOTATION_INTEGER_DIGITS) <= item < 10**MAX_ANNOTATION_INTEGER_DIGITS:
                raise ValueError(
                    f"task run annotation {name!r} must fit "
                    f"{MAX_ANNOTATION_INTEGER_DIGITS} decimal digits"
                )
            return
        if isinstance(item, float):
            if not math.isfinite(item):
                raise ValueError(f"task run annotation {name!r} must be a finite number")
            return
        raise ValueError(
            f"task run annotation {name!r} must be a JSON scalar (str, int, float, bool or "
            f"None), got {type(item).__name__}"
        )

    @model_validator(mode="after")
    def _serialised_size_is_bounded(self) -> TaskRunAnnotations:
        size = len(self.as_text().encode("utf-8"))
        if size > MAX_RUN_ANNOTATIONS_BYTES:
            raise ValueError(
                f"task run annotations serialise to {size} bytes, more than "
                f"{MAX_RUN_ANNOTATIONS_BYTES}"
            )
        return self

    def as_text(self) -> str:
        """The canonical JSON text a text column stores.

        Keys are sorted and separators are tight, so the same container always
        produces the same text -- a stored value and a re-read one compare
        equal, and the byte bound above measures this exact form.
        """
        return json.dumps(
            dict(self.values),
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )

    @classmethod
    def from_text(cls, text: str) -> TaskRunAnnotations:
        """Validate the JSON text a text column holds back into a container.

        A column that was added to an existing table may still hold the empty
        string; ``""`` reads as the empty container, which is what a run that
        predates the container means. Anything else must be a JSON object of
        scalars, and a refusal names the column instead of leaking a decoder
        traceback.
        """
        if not isinstance(text, str):
            raise ValidationError(
                f"task run annotations text must be a string, got {type(text).__name__}"
            )
        if not text.strip():
            return cls()
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise ValidationError(
                "stored task run annotations are not valid JSON",
                details={"reason": exc.msg},
            ) from exc
        if not isinstance(data, dict):
            raise ValidationError("stored task run annotations must be a JSON object")
        try:
            return cls(values=data)
        except pydantic.ValidationError as exc:
            raise ValidationError(
                "stored task run annotations do not satisfy their bounds",
                details={"entries": len(data), "error_count": exc.error_count()},
            ) from exc


__all__ = [
    "ANNOTATION_KEY_PATTERN",
    "MAX_ANNOTATION_INTEGER_DIGITS",
    "MAX_ANNOTATION_VALUE_LENGTH",
    "MAX_RUN_ANNOTATIONS",
    "MAX_RUN_ANNOTATIONS_BYTES",
    "TaskRunAnnotations",
]
