# src/rhosocial/agentplane/assist/conversation.py

"""Conversation contracts: roles, message parts, messages and sessions.

A message is a sequence of typed parts, not one string. Parts carry a stable
id so a streaming producer can update the same part in place, and tool parts
carry the tool state machine. Media is always a reference by id, never bytes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, fields
from enum import Enum
from typing import Any, ClassVar
from uuid import UUID

from ..errors import ValidationError
from .serialization import SCHEMA_VERSION, JsonShape
from .tools import ChangeCard, ToolCall, ToolCallDisplay, ToolOutcome, ToolState


class Role(str, Enum):
    """Who produced a message."""

    USER = "user"
    ASSISTANT = "assistant"
    TOOL = "tool"
    SUMMARY = "summary"


class PartKind(str, Enum):
    """The stable discriminator of a message part.

    Published values are never renamed; new kinds are appended.
    """

    TEXT = "text"
    REASONING = "reasoning"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    FILE_REF = "file_ref"
    CHANGE = "change"
    SUMMARY = "summary"
    STEP = "step"


@dataclass(frozen=True, kw_only=True)
class MessagePart:
    """Base of the part discriminated union.

    Every part has a stable ``id`` and a ``finished`` flag. The concrete kind is
    a class variable, so it is not a constructor argument: a caller picks the
    class, not the discriminator.
    """

    id: str
    finished: bool = False

    kind: ClassVar[PartKind]

    def __post_init__(self) -> None:
        if not self.id:
            raise ValidationError("message part needs a non-empty id")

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
        """Validate the envelope (version, kind, exact fields) of one part."""
        where = cls.__name__
        names = {item.name for item in fields(cls)}
        payload = JsonShape.fields(data, {"schema_version", "kind"} | names, where=where)
        JsonShape.version(payload, where=where)
        if payload.get("kind") != cls.kind.value:
            raise ValueError(f"{where}.kind must be {cls.kind.value!r}")
        return payload

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> MessagePart:
        payload = JsonShape.object(data, where="message part")
        kind = PartKind(JsonShape.text(payload, "kind", where="message part"))
        return PART_TYPES[kind].from_json(payload)


@dataclass(frozen=True, kw_only=True)
class TextPart(MessagePart):
    """Visible assistant or user text."""

    kind: ClassVar[PartKind] = PartKind.TEXT
    text: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.text, str):
            raise ValidationError("text part text must be a string")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TextPart:
        payload = cls.fields_of(data)
        where = "text part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            text=JsonShape.text(payload, "text", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class ReasoningPart(MessagePart):
    """The model's thinking; displayable, collapsible, never merged into text."""

    kind: ClassVar[PartKind] = PartKind.REASONING
    text: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.text, str):
            raise ValidationError("reasoning part text must be a string")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ReasoningPart:
        payload = cls.fields_of(data)
        where = "reasoning part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            text=JsonShape.text(payload, "text", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class ToolCallPart(MessagePart):
    """One tool call, its state machine position and its display projection."""

    kind: ClassVar[PartKind] = PartKind.TOOL_CALL
    call: ToolCall
    state: ToolState = ToolState.PENDING
    display: ToolCallDisplay | None = None

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.call, ToolCall):
            raise ValidationError("tool call part needs a ToolCall")
        if not isinstance(self.state, ToolState):
            raise ValidationError("tool call part state must be a ToolState")
        if self.display is not None and not isinstance(self.display, ToolCallDisplay):
            raise ValidationError("tool call part display must be a ToolCallDisplay or None")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolCallPart:
        payload = cls.fields_of(data)
        where = "tool call part"
        raw_display = payload.get("display")
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            call=ToolCall.from_json(payload.get("call")),
            state=ToolState(JsonShape.text(payload, "state", where=where)),
            display=None if raw_display is None else ToolCallDisplay.from_json(raw_display),
        )


@dataclass(frozen=True, kw_only=True)
class ToolResultPart(MessagePart):
    """The outcome of a tool call, linked by ``call_id``."""

    kind: ClassVar[PartKind] = PartKind.TOOL_RESULT
    call_id: str
    outcome: ToolOutcome

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.call_id:
            raise ValidationError("tool result part needs a non-empty call_id")
        if not isinstance(self.outcome, ToolOutcome):
            raise ValidationError("tool result part needs a ToolOutcome")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ToolResultPart:
        payload = cls.fields_of(data)
        where = "tool result part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            call_id=JsonShape.text(payload, "call_id", where=where),
            outcome=ToolOutcome.from_json(payload.get("outcome")),
        )


@dataclass(frozen=True, kw_only=True)
class FileRefPart(MessagePart):
    """A media or file reference: the id, never the bytes."""

    kind: ClassVar[PartKind] = PartKind.FILE_REF
    media_id: str
    media_type: str = ""
    name: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.media_id:
            raise ValidationError("file reference part needs a non-empty media_id")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> FileRefPart:
        payload = cls.fields_of(data)
        where = "file reference part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            media_id=JsonShape.text(payload, "media_id", where=where),
            media_type=JsonShape.text(payload, "media_type", where=where),
            name=JsonShape.text(payload, "name", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class ChangePart(MessagePart):
    """A proposed or applied content change, shown as a change card."""

    kind: ClassVar[PartKind] = PartKind.CHANGE
    change: ChangeCard
    applied: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.change, ChangeCard):
            raise ValidationError("change part needs a ChangeCard")
        if not isinstance(self.applied, bool):
            raise ValidationError("change part applied must be a boolean")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ChangePart:
        payload = cls.fields_of(data)
        where = "change part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            change=ChangeCard.from_json(payload.get("change")),
            applied=JsonShape.boolean(payload, "applied", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class SummaryPart(MessagePart):
    """Compressed older conversation; ``covers`` names the replaced parts."""

    kind: ClassVar[PartKind] = PartKind.SUMMARY
    text: str = ""
    covers: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        super().__post_init__()
        covers = tuple(self.covers)
        if any(not isinstance(item, str) for item in covers):
            raise ValidationError("summary covers must be part ids")
        object.__setattr__(self, "covers", covers)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SummaryPart:
        payload = cls.fields_of(data)
        where = "summary part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            text=JsonShape.text(payload, "text", where=where),
            covers=tuple(JsonShape.items(payload, "covers", where=where)),
        )


@dataclass(frozen=True, kw_only=True)
class StepPart(MessagePart):
    """The boundary of one model/tool round trip."""

    kind: ClassVar[PartKind] = PartKind.STEP
    index: int

    def __post_init__(self) -> None:
        super().__post_init__()
        if self.index < 0:
            raise ValidationError("step index must not be negative")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> StepPart:
        payload = cls.fields_of(data)
        where = "step part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            index=JsonShape.integer(payload, "index", where=where),
        )


#: The discriminated-union registry: one class per part kind.
PART_TYPES: dict[PartKind, type[MessagePart]] = {
    PartKind.TEXT: TextPart,
    PartKind.REASONING: ReasoningPart,
    PartKind.TOOL_CALL: ToolCallPart,
    PartKind.TOOL_RESULT: ToolResultPart,
    PartKind.FILE_REF: FileRefPart,
    PartKind.CHANGE: ChangePart,
    PartKind.SUMMARY: SummaryPart,
    PartKind.STEP: StepPart,
}


@dataclass(frozen=True)
class Message:
    """One turn of a conversation, made of ordered parts."""

    role: Role
    parts: tuple[MessagePart, ...] = ()
    seq: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.role, Role):
            raise ValidationError(f"message role must be a Role, got {self.role!r}")
        parts = tuple(self.parts)
        seen: set[str] = set()
        for part in parts:
            if not isinstance(part, MessagePart):
                raise ValidationError(f"message parts must be MessagePart, got {part!r}")
            if part.id in seen:
                raise ValidationError(f"duplicate part id {part.id!r} in message")
            seen.add(part.id)
        object.__setattr__(self, "parts", parts)
        if self.seq is not None and self.seq < 0:
            raise ValidationError("message seq must not be negative")

    def part(self, part_id: str) -> MessagePart | None:
        for part in self.parts:
            if part.id == part_id:
                return part
        return None

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "role": self.role.value,
            "parts": [part.to_json() for part in self.parts],
            "seq": self.seq,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Message:
        where = "message"
        payload = JsonShape.fields(data, {"schema_version", "role", "parts", "seq"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            role=Role(JsonShape.text(payload, "role", where=where)),
            parts=tuple(
                MessagePart.from_json(item)
                for item in JsonShape.items(payload, "parts", where=where)
            ),
            seq=JsonShape.optional_integer(payload, "seq", where=where),
        )


@dataclass(frozen=True)
class Session:
    """A conversation owned by one opaque subject.

    ``document_id`` is the application's own association; the framework never
    interprets it. ``revision`` orders persisted snapshots of the session.
    """

    id: UUID
    owner: str
    document_id: UUID | None = None
    revision: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.id, UUID):
            raise ValidationError("session id must be a UUID")
        if not self.owner:
            raise ValidationError("session owner must be non-empty")
        if self.document_id is not None and not isinstance(self.document_id, UUID):
            raise ValidationError("session document_id must be a UUID or None")
        if self.revision < 0:
            raise ValidationError("session revision must not be negative")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "id": str(self.id),
            "owner": self.owner,
            "document_id": None if self.document_id is None else str(self.document_id),
            "revision": self.revision,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> Session:
        where = "session"
        payload = JsonShape.fields(
            data, {"schema_version", "id", "owner", "document_id", "revision"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            id=JsonShape.uuid(payload, "id", where=where),
            owner=JsonShape.text(payload, "owner", where=where),
            document_id=JsonShape.optional_uuid(payload, "document_id", where=where),
            revision=JsonShape.integer(payload, "revision", where=where),
        )
