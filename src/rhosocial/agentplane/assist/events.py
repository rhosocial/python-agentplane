# src/rhosocial/agentplane/assist/events.py

"""The typed assistant event stream and its fold.

Events are part-centric: a producer creates a part, updates it in place, and
finishes it; tool state changes and step boundaries are events too. Folding
them yields an ``AssistantReply`` whose ``text`` is only the concatenation of
text parts, so a plain-text client keeps working while a rich client reads the
parts.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, fields, replace
from enum import Enum
from typing import Any, ClassVar
from uuid import UUID

from ..errors import ValidationError
from .context import ContextUsage
from .conversation import MessagePart, StepPart, SummaryPart, TextPart, ToolCallPart
from .serialization import SCHEMA_VERSION, JsonShape
from .tools import ToolCallDisplay, ToolState


class EventKind(str, Enum):
    """The stable discriminator of an assistant event."""

    PART_CREATED = "part.created"
    PART_UPDATED = "part.updated"
    PART_FINISHED = "part.finished"
    TOOL_STATE = "tool.state"
    STEP_STARTED = "step.started"
    STEP_FINISHED = "step.finished"
    SUGGESTION_CREATED = "suggestion.created"
    ERROR = "error"
    SESSION_COMPACTED = "session.compacted"
    CONTEXT_USAGE = "context.usage"


@dataclass(frozen=True, kw_only=True)
class AssistantEvent:
    """Base of the event discriminated union; the kind is a class variable."""

    kind: ClassVar[EventKind]

    def to_json(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "schema_version": SCHEMA_VERSION,
            "kind": self.kind.value,
        }
        for item in fields(self):
            payload[item.name] = JsonShape.encode(getattr(self, item.name))
        return payload

    @classmethod
    def fields_of(cls, data: Mapping[str, Any]) -> dict[str, Any]:
        """Validate the envelope (version, kind, exact fields) of one event."""
        where = cls.__name__
        names = {item.name for item in fields(cls)}
        payload = JsonShape.fields(data, {"schema_version", "kind"} | names, where=where)
        JsonShape.version(payload, where=where)
        if payload.get("kind") != cls.kind.value:
            raise ValueError(f"{where}.kind must be {cls.kind.value!r}")
        return payload

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> AssistantEvent:
        payload = JsonShape.object(data, where="assistant event")
        kind = EventKind(JsonShape.text(payload, "kind", where="assistant event"))
        return EVENT_TYPES[kind].from_json(payload)


@dataclass(frozen=True, kw_only=True)
class PartCreated(AssistantEvent):
    """A new part enters the reply, at the end (creation order)."""

    kind: ClassVar[EventKind] = EventKind.PART_CREATED
    part: MessagePart

    def __post_init__(self) -> None:
        if not isinstance(self.part, MessagePart):
            raise ValidationError(f"part.created needs a MessagePart, got {self.part!r}")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> PartCreated:
        payload = cls.fields_of(data)
        return cls(part=MessagePart.from_json(payload.get("part")))


@dataclass(frozen=True, kw_only=True)
class PartUpdated(AssistantEvent):
    """A part with the same id is replaced (streaming in place)."""

    kind: ClassVar[EventKind] = EventKind.PART_UPDATED
    part: MessagePart

    def __post_init__(self) -> None:
        if not isinstance(self.part, MessagePart):
            raise ValidationError(f"part.updated needs a MessagePart, got {self.part!r}")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> PartUpdated:
        payload = cls.fields_of(data)
        return cls(part=MessagePart.from_json(payload.get("part")))


@dataclass(frozen=True, kw_only=True)
class PartFinished(AssistantEvent):
    """The part with this id stops changing."""

    kind: ClassVar[EventKind] = EventKind.PART_FINISHED
    part_id: str

    def __post_init__(self) -> None:
        if not self.part_id:
            raise ValidationError("part.finished needs a non-empty part_id")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> PartFinished:
        payload = cls.fields_of(data)
        return cls(part_id=JsonShape.text(payload, "part_id", where="part.finished event"))


@dataclass(frozen=True, kw_only=True)
class ToolStateChanged(AssistantEvent):
    """A tool call moves in its state machine, optionally refreshing its display."""

    kind: ClassVar[EventKind] = EventKind.TOOL_STATE
    call_id: str
    state: ToolState
    display: ToolCallDisplay | None = None

    def __post_init__(self) -> None:
        if not self.call_id:
            raise ValidationError("tool.state needs a non-empty call_id")
        if not isinstance(self.state, ToolState):
            raise ValidationError(f"tool.state needs a ToolState, got {self.state!r}")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolStateChanged:
        payload = cls.fields_of(data)
        where = "tool.state event"
        raw_display = payload.get("display")
        return cls(
            call_id=JsonShape.text(payload, "call_id", where=where),
            state=ToolState(JsonShape.text(payload, "state", where=where)),
            display=None if raw_display is None else ToolCallDisplay.from_json(raw_display),
        )


@dataclass(frozen=True, kw_only=True)
class StepStarted(AssistantEvent):
    """A model/tool round trip begins."""

    kind: ClassVar[EventKind] = EventKind.STEP_STARTED
    index: int

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValidationError("step index must not be negative")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> StepStarted:
        payload = cls.fields_of(data)
        return cls(index=JsonShape.integer(payload, "index", where="step.started event"))


@dataclass(frozen=True, kw_only=True)
class StepFinished(AssistantEvent):
    """The round trip with this index ends."""

    kind: ClassVar[EventKind] = EventKind.STEP_FINISHED
    index: int

    def __post_init__(self) -> None:
        if self.index < 0:
            raise ValidationError("step index must not be negative")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> StepFinished:
        payload = cls.fields_of(data)
        return cls(index=JsonShape.integer(payload, "index", where="step.finished event"))


@dataclass(frozen=True, kw_only=True)
class SuggestionCreated(AssistantEvent):
    """A suggestion exists; the application owns its content."""

    kind: ClassVar[EventKind] = EventKind.SUGGESTION_CREATED
    suggestion_id: UUID

    def __post_init__(self) -> None:
        if not isinstance(self.suggestion_id, UUID):
            raise ValidationError("suggestion.created needs a UUID")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SuggestionCreated:
        payload = cls.fields_of(data)
        return cls(
            suggestion_id=JsonShape.uuid(payload, "suggestion_id", where="suggestion.created event")
        )


@dataclass(frozen=True, kw_only=True)
class ErrorRaised(AssistantEvent):
    """A failure the reply should surface."""

    kind: ClassVar[EventKind] = EventKind.ERROR
    message: str
    code: str = ""

    def __post_init__(self) -> None:
        if not self.message:
            raise ValidationError("error event needs a non-empty message")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ErrorRaised:
        payload = cls.fields_of(data)
        where = "error event"
        return cls(
            message=JsonShape.text(payload, "message", where=where),
            code=JsonShape.text(payload, "code", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class SessionCompacted(AssistantEvent):
    """Older conversation was compressed into one summary part."""

    kind: ClassVar[EventKind] = EventKind.SESSION_COMPACTED
    summary_part_id: str
    summary: str

    def __post_init__(self) -> None:
        if not self.summary_part_id:
            raise ValidationError("session.compacted needs a non-empty summary_part_id")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SessionCompacted:
        payload = cls.fields_of(data)
        where = "session.compacted event"
        return cls(
            summary_part_id=JsonShape.text(payload, "summary_part_id", where=where),
            summary=JsonShape.text(payload, "summary", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class ContextUsageReported(AssistantEvent):
    """The latest context accounting for the session."""

    kind: ClassVar[EventKind] = EventKind.CONTEXT_USAGE
    usage: ContextUsage

    def __post_init__(self) -> None:
        if not isinstance(self.usage, ContextUsage):
            raise ValidationError("context.usage needs a ContextUsage")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ContextUsageReported:
        payload = cls.fields_of(data)
        return cls(usage=ContextUsage.from_json(payload.get("usage")))


#: The discriminated-union registry: one class per event kind.
EVENT_TYPES: dict[EventKind, type[AssistantEvent]] = {
    EventKind.PART_CREATED: PartCreated,
    EventKind.PART_UPDATED: PartUpdated,
    EventKind.PART_FINISHED: PartFinished,
    EventKind.TOOL_STATE: ToolStateChanged,
    EventKind.STEP_STARTED: StepStarted,
    EventKind.STEP_FINISHED: StepFinished,
    EventKind.SUGGESTION_CREATED: SuggestionCreated,
    EventKind.ERROR: ErrorRaised,
    EventKind.SESSION_COMPACTED: SessionCompacted,
    EventKind.CONTEXT_USAGE: ContextUsageReported,
}


@dataclass(frozen=True)
class AssistantReply:
    """The folded state of one assistant turn.

    ``parts`` is in creation order; ``text`` is only text parts, so reasoning,
    summaries and tool results never leak into a plain-text client.
    """

    parts: tuple[MessagePart, ...] = ()
    suggestions: tuple[UUID, ...] = ()
    errors: tuple[str, ...] = ()
    usage: ContextUsage | None = None

    def __post_init__(self) -> None:
        parts = tuple(self.parts)
        seen: set[str] = set()
        for part in parts:
            if not isinstance(part, MessagePart):
                raise ValidationError(f"reply parts must be MessagePart, got {part!r}")
            if part.id in seen:
                raise ValidationError(f"duplicate part id {part.id!r}")
            seen.add(part.id)
        object.__setattr__(self, "parts", parts)
        suggestions = tuple(self.suggestions)
        for suggestion in suggestions:
            if not isinstance(suggestion, UUID):
                raise ValidationError(f"reply suggestions must be UUIDs, got {suggestion!r}")
        object.__setattr__(self, "suggestions", suggestions)
        errors = tuple(self.errors)
        if any(not isinstance(error, str) for error in errors):
            raise ValidationError("reply errors must be strings")
        object.__setattr__(self, "errors", errors)

    @property
    def text(self) -> str:
        """The plain-text projection: text parts only, in order."""
        return "".join(part.text for part in self.parts if isinstance(part, TextPart))

    @property
    def tools(self) -> tuple[ToolCallPart, ...]:
        """The tool call parts, in creation order."""
        return tuple(part for part in self.parts if isinstance(part, ToolCallPart))

    def part(self, part_id: str) -> MessagePart | None:
        for part in self.parts:
            if part.id == part_id:
                return part
        return None

    def replace_part(self, part: MessagePart) -> AssistantReply:
        """A new reply with the part of the same id replaced; unknown ids raise."""
        if self.part(part.id) is None:
            raise ValidationError(f"unknown part id {part.id!r}")
        return replace(
            self,
            parts=tuple(part if existing.id == part.id else existing for existing in self.parts),
        )

    def apply(self, event: AssistantEvent) -> AssistantReply:
        """Fold one event into a new reply (never mutating this one)."""
        if isinstance(event, PartCreated):
            if self.part(event.part.id) is not None:
                raise ValidationError(f"duplicate part id {event.part.id!r}")
            return replace(self, parts=self.parts + (event.part,))
        if isinstance(event, PartUpdated):
            return self.replace_part(event.part)
        if isinstance(event, PartFinished):
            part = self.part(event.part_id)
            if part is None:
                raise ValidationError(f"unknown part id {event.part_id!r}")
            return self.replace_part(replace(part, finished=True))
        if isinstance(event, ToolStateChanged):
            found = False
            parts: list[MessagePart] = []
            for part in self.parts:
                if isinstance(part, ToolCallPart) and part.call.call_id == event.call_id:
                    if event.state is not part.state and not part.state.can_move_to(event.state):
                        raise ValidationError(
                            f"tool call {event.call_id!r} cannot move from "
                            f"{part.state.value!r} to {event.state.value!r}"
                        )
                    found = True
                    display = part.display if event.display is None else event.display
                    parts.append(replace(part, state=event.state, display=display))
                else:
                    parts.append(part)
            if not found:
                raise ValidationError(f"unknown tool call id {event.call_id!r}")
            return replace(self, parts=tuple(parts))
        if isinstance(event, StepStarted):
            if any(isinstance(part, StepPart) and part.index == event.index for part in self.parts):
                raise ValidationError(f"step {event.index} already started")
            return replace(
                self,
                parts=self.parts + (StepPart(id=f"step-{event.index}", index=event.index),),
            )
        if isinstance(event, StepFinished):
            for part in self.parts:
                if isinstance(part, StepPart) and part.index == event.index:
                    return self.replace_part(replace(part, finished=True))
            raise ValidationError(f"unknown step index {event.index!r}")
        if isinstance(event, SuggestionCreated):
            if event.suggestion_id in self.suggestions:
                return self
            return replace(self, suggestions=self.suggestions + (event.suggestion_id,))
        if isinstance(event, ErrorRaised):
            return replace(self, errors=self.errors + (event.message,))
        if isinstance(event, SessionCompacted):
            summary = SummaryPart(id=event.summary_part_id, text=event.summary, finished=True)
            if self.part(event.summary_part_id) is None:
                return replace(self, parts=self.parts + (summary,))
            return self.replace_part(summary)
        if isinstance(event, ContextUsageReported):
            return replace(self, usage=event.usage)
        raise ValidationError(f"unsupported event {event!r}")

    @classmethod
    def fold(
        cls, events: Iterable[AssistantEvent], initial: AssistantReply | None = None
    ) -> AssistantReply:
        """Apply events in order, starting from ``initial`` or an empty reply."""
        reply = initial if initial is not None else cls()
        for event in events:
            reply = reply.apply(event)
        return reply

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "parts": [part.to_json() for part in self.parts],
            "suggestions": [str(suggestion) for suggestion in self.suggestions],
            "errors": list(self.errors),
            "usage": None if self.usage is None else self.usage.to_json(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> AssistantReply:
        where = "assistant reply"
        payload = JsonShape.fields(
            data, {"schema_version", "parts", "suggestions", "errors", "usage"}, where=where
        )
        JsonShape.version(payload, where=where)
        raw_usage = payload.get("usage")
        return cls(
            parts=tuple(
                MessagePart.from_json(item)
                for item in JsonShape.items(payload, "parts", where=where)
            ),
            suggestions=tuple(
                UUID(item) for item in JsonShape.items(payload, "suggestions", where=where)
            ),
            errors=tuple(JsonShape.items(payload, "errors", where=where)),
            usage=None if raw_usage is None else ContextUsage.from_json(raw_usage),
        )
