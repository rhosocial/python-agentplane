# src/rhosocial/agentplane/assist/tools/contracts.py

"""Tool contracts: declarations, registry, authorisation and execution.

The framework defines shapes only. What a tool means, which scope it needs and
whether a subject may call it are the application's decisions, supplied as
callbacks. Only the protocols that do I/O (executors) come in an ``X`` /
``AsyncX`` pair; the authoriser is a synchronous decision.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable

from ...errors import ValidationError
from ..serialization import SCHEMA_VERSION, JsonShape

#: Tool names travel to model providers, so they use the provider-safe alphabet.
TOOL_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: One-line display limits; a tool preview is a glance, not a document.
MAX_TITLE_CHARS = 80
MAX_PREVIEW_CHARS = 160


class ToolState(str, Enum):
    """The lifecycle of one tool call.

    ``refused`` is the server-side authorisation refusal, distinct from
    ``error`` (the tool ran and failed).
    """

    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    ERROR = "error"
    REFUSED = "refused"

    @classmethod
    def terminal_values(cls) -> frozenset[ToolState]:
        """The states a call cannot leave."""
        return frozenset({cls.COMPLETED, cls.ERROR, cls.REFUSED})

    @classmethod
    def transitions(cls) -> Mapping[ToolState, frozenset[ToolState]]:
        """The legal moves of the call state machine."""
        return {
            cls.PENDING: frozenset({cls.RUNNING, cls.REFUSED}),
            cls.RUNNING: frozenset({cls.COMPLETED, cls.ERROR, cls.REFUSED}),
            cls.COMPLETED: frozenset(),
            cls.ERROR: frozenset(),
            cls.REFUSED: frozenset(),
        }

    def can_move_to(self, target: ToolState) -> bool:
        return target in ToolState.transitions()[self]

    @property
    def terminal(self) -> bool:
        return self in ToolState.terminal_values()


@dataclass(frozen=True)
class ToolCall:
    """A model's request to run one tool."""

    call_id: str
    name: str
    arguments: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.call_id:
            raise ValidationError("tool call needs a non-empty call_id")
        if not TOOL_NAME_PATTERN.match(self.name):
            raise ValidationError(f"tool name {self.name!r} must match {TOOL_NAME_PATTERN.pattern}")
        object.__setattr__(
            self, "arguments", JsonShape.native(self.arguments, where="tool call arguments")
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "call_id": self.call_id,
            "name": self.name,
            "arguments": JsonShape.encode(self.arguments),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolCall:
        where = "tool call"
        payload = JsonShape.fields(
            data, {"schema_version", "call_id", "name", "arguments"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            call_id=JsonShape.text(payload, "call_id", where=where),
            name=JsonShape.text(payload, "name", where=where),
            arguments=JsonShape.object(payload.get("arguments"), where=f"{where}.arguments"),
        )


@dataclass(frozen=True)
class ChangeCard:
    """A change summary attached to a tool display.

    ``diff_ref`` is an opaque application reference to its own diff view; the
    card never embeds the diff itself and never HTML.
    """

    label: str
    added: int = 0
    removed: int = 0
    diff_ref: str = ""

    def __post_init__(self) -> None:
        if not self.label:
            raise ValidationError("change card needs a non-empty label")
        if self.added < 0 or self.removed < 0:
            raise ValidationError("change card counts must not be negative")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "label": self.label,
            "added": self.added,
            "removed": self.removed,
            "diff_ref": self.diff_ref,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ChangeCard:
        where = "change card"
        payload = JsonShape.fields(
            data, {"schema_version", "label", "added", "removed", "diff_ref"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            label=JsonShape.text(payload, "label", where=where),
            added=JsonShape.integer(payload, "added", where=where),
            removed=JsonShape.integer(payload, "removed", where=where),
            diff_ref=JsonShape.text(payload, "diff_ref", where=where),
        )


@dataclass(frozen=True)
class ToolCallDisplay:
    """The typed projection a tool call shows in an interface.

    ``title`` and ``preview`` are filled server-side; the preview is one line
    and bounded. Collapsed/expanded state belongs to the interface, not here.
    """

    title: str
    preview: str
    state: ToolState = ToolState.PENDING
    change: ChangeCard | None = None

    def __post_init__(self) -> None:
        if not self.title:
            raise ValidationError("tool display needs a non-empty title")
        if "\n" in self.title or "\r" in self.title:
            raise ValidationError("tool display title must be a single line")
        if len(self.title) > MAX_TITLE_CHARS:
            raise ValidationError(f"tool display title exceeds {MAX_TITLE_CHARS} characters")
        if "\n" in self.preview or "\r" in self.preview:
            raise ValidationError("tool display preview must be a single line")
        if len(self.preview) > MAX_PREVIEW_CHARS:
            raise ValidationError(f"tool display preview exceeds {MAX_PREVIEW_CHARS} characters")

    @classmethod
    def for_call(
        cls,
        title: str,
        preview: str,
        *,
        state: ToolState = ToolState.PENDING,
        change: ChangeCard | None = None,
    ) -> ToolCallDisplay:
        """Build a compliant display from arbitrary single- or multi-line text."""
        flat_title = " ".join(title.split())
        flat_preview = " ".join(preview.split())
        return cls(
            title=flat_title[:MAX_TITLE_CHARS],
            preview=flat_preview[:MAX_PREVIEW_CHARS],
            state=state,
            change=change,
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "title": self.title,
            "preview": self.preview,
            "state": self.state.value,
            "change": self.change.to_json() if self.change is not None else None,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolCallDisplay:
        where = "tool call display"
        payload = JsonShape.fields(
            data, {"schema_version", "title", "preview", "state", "change"}, where=where
        )
        JsonShape.version(payload, where=where)
        raw_change = payload.get("change")
        return cls(
            title=JsonShape.text(payload, "title", where=where),
            preview=JsonShape.text(payload, "preview", where=where),
            state=ToolState(JsonShape.text(payload, "state", where=where)),
            change=None if raw_change is None else ChangeCard.from_json(raw_change),
        )


@dataclass(frozen=True)
class ToolOutcome:
    """The three-state result of one tool call: ok / error / refused."""

    state: ToolState
    content: str = ""
    error: str | None = None
    data: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.state.terminal:
            raise ValidationError(f"tool outcome state {self.state.value!r} is not terminal")
        if self.state is ToolState.COMPLETED and self.error is not None:
            raise ValidationError("a completed outcome carries no error")
        if self.state is ToolState.ERROR and not self.error:
            raise ValidationError("an error outcome needs an error message")
        object.__setattr__(self, "data", JsonShape.native(self.data, where="tool outcome data"))

    @classmethod
    def ok(cls, content: str = "", *, data: Mapping[str, Any] | None = None) -> ToolOutcome:
        return cls(state=ToolState.COMPLETED, content=content, data=data or {})

    @classmethod
    def failed(cls, error: str, *, content: str = "") -> ToolOutcome:
        return cls(state=ToolState.ERROR, content=content, error=error)

    @classmethod
    def refused(cls, reason: str) -> ToolOutcome:
        return cls(state=ToolState.REFUSED, error=reason)

    @property
    def succeeded(self) -> bool:
        return self.state is ToolState.COMPLETED

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "state": self.state.value,
            "content": self.content,
            "error": self.error,
            "data": JsonShape.encode(self.data),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolOutcome:
        where = "tool outcome"
        payload = JsonShape.fields(
            data, {"schema_version", "state", "content", "error", "data"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            state=ToolState(JsonShape.text(payload, "state", where=where)),
            content=JsonShape.text(payload, "content", where=where),
            error=JsonShape.optional_text(payload, "error", where=where),
            data=JsonShape.object(payload.get("data"), where=f"{where}.data"),
        )


@dataclass(frozen=True)
class ToolSpec:
    """One tool's declaration, as the model and the authoriser see it."""

    name: str
    description: str
    schema: Mapping[str, Any]
    required_scope: str | None = None

    def __post_init__(self) -> None:
        if not TOOL_NAME_PATTERN.match(self.name):
            raise ValidationError(f"tool name {self.name!r} must match {TOOL_NAME_PATTERN.pattern}")
        if not self.description:
            raise ValidationError("tool spec needs a non-empty description")
        if self.required_scope is not None and not self.required_scope:
            raise ValidationError("required_scope must be a non-empty string or None")
        object.__setattr__(self, "schema", JsonShape.native(self.schema, where="tool spec schema"))

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "description": self.description,
            "schema": JsonShape.encode(self.schema),
            "required_scope": self.required_scope,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolSpec:
        where = "tool spec"
        payload = JsonShape.fields(
            data,
            {"schema_version", "name", "description", "schema", "required_scope"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            name=JsonShape.text(payload, "name", where=where),
            description=JsonShape.text(payload, "description", where=where),
            schema=JsonShape.object(payload.get("schema"), where=f"{where}.schema"),
            required_scope=JsonShape.optional_text(payload, "required_scope", where=where),
        )


@runtime_checkable
class ToolAuthorizer(Protocol):
    """The application's decision: may this subject call this tool?

    The framework only defines the callback shape. Scope vocabulary and policy
    belong to the application.
    """

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool: ...


@runtime_checkable
class ToolExecutor(Protocol):
    """Runs one tool call (synchronous track)."""

    def execute(self, call: ToolCall) -> ToolOutcome: ...


@runtime_checkable
class AsyncToolExecutor(Protocol):
    """Runs one tool call (asynchronous track); same method name."""

    async def execute(self, call: ToolCall) -> ToolOutcome: ...


@dataclass(frozen=True)
class ToolRegistry:
    """Declared tools plus the authorisation callback.

    This is a runtime composition object, not a wire value: the authoriser is
    behaviour and cannot be serialised. The specs inside it round-trip on their
    own. ``permits`` enforces ``required_scope`` before asking the authoriser,
    so an authoriser cannot accidentally widen a declaration.
    """

    specs: Mapping[str, ToolSpec]
    authorizer: ToolAuthorizer

    def __post_init__(self) -> None:
        if not isinstance(self.authorizer, ToolAuthorizer):
            raise ValidationError("tool registry needs a ToolAuthorizer")
        for name, spec in self.specs.items():
            if name != spec.name:
                raise ValidationError(
                    f"tool registry key {name!r} does not match spec name {spec.name!r}"
                )
        object.__setattr__(self, "specs", dict(self.specs))

    def spec(self, name: str) -> ToolSpec | None:
        return self.specs.get(name)

    def permits(self, name: str, *, subject: str, scopes: frozenset[str]) -> bool:
        spec = self.specs.get(name)
        if spec is None:
            return False
        if spec.required_scope is not None and spec.required_scope not in scopes:
            return False
        return bool(self.authorizer.permits(spec, subject=subject, scopes=scopes))


@dataclass(frozen=True)
class ToolBudget:
    """Remaining allowances for a tool loop.

    Frozen: ``spend`` returns the next budget instead of mutating this one.
    ``bound`` is the truncation policy for tool results, the main context
    inflater.
    """

    calls: int = 16
    seconds: float | None = None
    result_chars: int = 8000

    def __post_init__(self) -> None:
        if self.calls < 0:
            raise ValidationError("tool budget calls must not be negative")
        if self.seconds is not None and self.seconds < 0:
            raise ValidationError("tool budget seconds must not be negative")
        if self.result_chars <= 0:
            raise ValidationError("tool budget result_chars must be positive")

    @property
    def exhausted(self) -> bool:
        return self.calls <= 0 or (self.seconds is not None and self.seconds <= 0)

    def spend(self, *, calls: int = 1, seconds: float = 0.0) -> ToolBudget:
        """The budget after one more call; never negative."""
        if calls < 0 or seconds < 0:
            raise ValidationError("spent calls and seconds must not be negative")
        remaining_seconds = None if self.seconds is None else max(self.seconds - seconds, 0.0)
        return ToolBudget(
            calls=max(self.calls - calls, 0),
            seconds=remaining_seconds,
            result_chars=self.result_chars,
        )

    def bound(self, text: str) -> str:
        """Truncate a tool result to ``result_chars``, marker included."""
        if len(text) <= self.result_chars:
            return text
        marker = "... [truncated]"
        keep = self.result_chars - len(marker)
        if keep <= 0:
            return text[: self.result_chars]
        return text[:keep] + marker

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "calls": self.calls,
            "seconds": self.seconds,
            "result_chars": self.result_chars,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolBudget:
        where = "tool budget"
        payload = JsonShape.fields(
            data, {"schema_version", "calls", "seconds", "result_chars"}, where=where
        )
        JsonShape.version(payload, where=where)
        seconds = payload.get("seconds")
        if seconds is not None and (
            isinstance(seconds, bool) or not isinstance(seconds, (int, float))
        ):
            raise TypeError(f"{where}.seconds must be a number or null")
        return cls(
            calls=JsonShape.integer(payload, "calls", where=where),
            seconds=None if seconds is None else float(seconds),
            result_chars=JsonShape.integer(payload, "result_chars", where=where),
        )
