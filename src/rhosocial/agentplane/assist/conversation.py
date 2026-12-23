# src/rhosocial/agentplane/assist/conversation.py

"""Conversation contracts: roles, message parts, messages and sessions.

A message is a sequence of typed parts, not one string. Parts carry a stable
id so a streaming producer can update the same part in place, and tool parts
carry the tool state machine. Media is always a reference by id, never bytes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, fields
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
    UI_TEXT = "ui_text"
    UI_MARKDOWN = "ui_markdown"
    UI_FORM = "ui_form"
    UI_CONFIRM = "ui_confirm"
    UI_CHOICE = "ui_choice"
    UI_DIFF = "ui_diff"
    UI_TABLE = "ui_table"
    UI_MEDIA = "ui_media"
    UI_ERROR = "ui_error"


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


#: Tones a UI text part can carry.
UI_TEXT_TONES: frozenset[str] = frozenset({"info", "notice", "muted"})

#: Field types a UI form field can declare.
UI_FIELD_TYPES: frozenset[str] = frozenset(
    {"text", "textarea", "number", "date", "select", "checkbox"}
)


@dataclass(frozen=True)
class UIField:
    """One input of a UI form: a name, a label and a constrained type."""

    name: str
    label: str
    field_type: str = "text"

    def __post_init__(self) -> None:
        if not self.name:
            raise ValidationError("ui field needs a non-empty name")
        if not self.label:
            raise ValidationError("ui field needs a non-empty label")
        if self.field_type not in UI_FIELD_TYPES:
            raise ValidationError(
                f"ui field type {self.field_type!r} must be one of {sorted(UI_FIELD_TYPES)}"
            )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "label": self.label,
            "field_type": self.field_type,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIField:
        where = "ui field"
        payload = JsonShape.fields(
            data, {"schema_version", "name", "label", "field_type"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            name=JsonShape.text(payload, "name", where=where),
            label=JsonShape.text(payload, "label", where=where),
            field_type=JsonShape.text(payload, "field_type", where=where),
        )


@dataclass(frozen=True)
class UIOption:
    """One choice of a UI choice part: the submitted value and its label."""

    value: str
    label: str

    def __post_init__(self) -> None:
        if not self.value:
            raise ValidationError("ui option needs a non-empty value")
        if not self.label:
            raise ValidationError("ui option needs a non-empty label")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "value": self.value,
            "label": self.label,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIOption:
        where = "ui option"
        payload = JsonShape.fields(data, {"schema_version", "value", "label"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            value=JsonShape.text(payload, "value", where=where),
            label=JsonShape.text(payload, "label", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIPart(MessagePart):
    """Base of the presentation parts a surface renders as interface elements.

    A UI part describes an element (text, form, table...) in typed data; it
    never carries HTML or a model-supplied schema to interpret. The concrete
    kind is still a class variable: a caller picks the class, and a renderer
    dispatches on ``kind`` against the surface's catalog.
    """


@dataclass(frozen=True, kw_only=True)
class UITextPart(UIPart):
    """Short interface text with a display tone."""

    kind: ClassVar[PartKind] = PartKind.UI_TEXT
    text: str = ""
    tone: str = "info"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.text, str):
            raise ValidationError("ui text part text must be a string")
        if self.tone not in UI_TEXT_TONES:
            raise ValidationError(
                f"ui text part tone {self.tone!r} must be one of {sorted(UI_TEXT_TONES)}"
            )

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UITextPart:
        payload = cls.fields_of(data)
        where = "ui text part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            text=JsonShape.text(payload, "text", where=where),
            tone=JsonShape.text(payload, "tone", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIMarkdownPart(UIPart):
    """Markdown the renderer decides how to display; never raw HTML."""

    kind: ClassVar[PartKind] = PartKind.UI_MARKDOWN
    markdown: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.markdown, str):
            raise ValidationError("ui markdown part markdown must be a string")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIMarkdownPart:
        payload = cls.fields_of(data)
        where = "ui markdown part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            markdown=JsonShape.text(payload, "markdown", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIFormPart(UIPart):
    """A form of typed fields submitted to a registered action."""

    kind: ClassVar[PartKind] = PartKind.UI_FORM
    title: str
    fields: tuple[UIField, ...] = ()
    submit_label: str = "Submit"
    action: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.title:
            raise ValidationError("ui form part needs a non-empty title")
        if not self.action:
            raise ValidationError("ui form part needs a non-empty action")
        if not self.submit_label:
            raise ValidationError("ui form part needs a non-empty submit_label")
        declared = tuple(self.fields)
        if not declared:
            raise ValidationError("ui form part needs at least one field")
        names: set[str] = set()
        for item in declared:
            if not isinstance(item, UIField):
                raise ValidationError("ui form part fields must be UIField")
            if item.name in names:
                raise ValidationError(f"duplicate ui form field name {item.name!r}")
            names.add(item.name)
        object.__setattr__(self, "fields", declared)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIFormPart:
        payload = cls.fields_of(data)
        where = "ui form part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            title=JsonShape.text(payload, "title", where=where),
            fields=tuple(
                UIField.from_json(item) for item in JsonShape.items(payload, "fields", where=where)
            ),
            submit_label=JsonShape.text(payload, "submit_label", where=where),
            action=JsonShape.text(payload, "action", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIConfirmPart(UIPart):
    """A yes/no decision on a registered action, with the values it submits."""

    kind: ClassVar[PartKind] = PartKind.UI_CONFIRM
    prompt: str
    confirm_label: str = "Confirm"
    cancel_label: str = "Cancel"
    action: str = ""
    values: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.prompt:
            raise ValidationError("ui confirm part needs a non-empty prompt")
        if not self.action:
            raise ValidationError("ui confirm part needs a non-empty action")
        if not self.confirm_label:
            raise ValidationError("ui confirm part needs a non-empty confirm_label")
        if not self.cancel_label:
            raise ValidationError("ui confirm part needs a non-empty cancel_label")
        object.__setattr__(
            self, "values", JsonShape.native(self.values, where="ui confirm part values")
        )

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIConfirmPart:
        payload = cls.fields_of(data)
        where = "ui confirm part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            prompt=JsonShape.text(payload, "prompt", where=where),
            confirm_label=JsonShape.text(payload, "confirm_label", where=where),
            cancel_label=JsonShape.text(payload, "cancel_label", where=where),
            action=JsonShape.text(payload, "action", where=where),
            values=JsonShape.object(payload.get("values"), where=f"{where}.values"),
        )


@dataclass(frozen=True, kw_only=True)
class UIChoicePart(UIPart):
    """A single choice among typed options, submitted to a registered action."""

    kind: ClassVar[PartKind] = PartKind.UI_CHOICE
    prompt: str
    options: tuple[UIOption, ...] = ()
    action: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.prompt:
            raise ValidationError("ui choice part needs a non-empty prompt")
        if not self.action:
            raise ValidationError("ui choice part needs a non-empty action")
        declared = tuple(self.options)
        if not declared:
            raise ValidationError("ui choice part needs at least one option")
        values: set[str] = set()
        for item in declared:
            if not isinstance(item, UIOption):
                raise ValidationError("ui choice part options must be UIOption")
            if item.value in values:
                raise ValidationError(f"duplicate ui choice option value {item.value!r}")
            values.add(item.value)
        object.__setattr__(self, "options", declared)

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIChoicePart:
        payload = cls.fields_of(data)
        where = "ui choice part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            prompt=JsonShape.text(payload, "prompt", where=where),
            options=tuple(
                UIOption.from_json(item)
                for item in JsonShape.items(payload, "options", where=where)
            ),
            action=JsonShape.text(payload, "action", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIDiffPart(UIPart):
    """A before/after pair shown as a diff; the renderer computes the hunks."""

    kind: ClassVar[PartKind] = PartKind.UI_DIFF
    before: str = ""
    after: str = ""
    label: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.before, str):
            raise ValidationError("ui diff part before must be a string")
        if not isinstance(self.after, str):
            raise ValidationError("ui diff part after must be a string")
        if not isinstance(self.label, str):
            raise ValidationError("ui diff part label must be a string")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIDiffPart:
        payload = cls.fields_of(data)
        where = "ui diff part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            before=JsonShape.text(payload, "before", where=where),
            after=JsonShape.text(payload, "after", where=where),
            label=JsonShape.text(payload, "label", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UITablePart(UIPart):
    """A rectangular table: every row has exactly one cell per column."""

    kind: ClassVar[PartKind] = PartKind.UI_TABLE
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[str, ...], ...] = ()

    def __post_init__(self) -> None:
        super().__post_init__()
        columns = tuple(self.columns)
        if not columns:
            raise ValidationError("ui table part needs at least one column")
        if any(not isinstance(item, str) or not item for item in columns):
            raise ValidationError("ui table part columns must be non-empty strings")
        if len(set(columns)) != len(columns):
            raise ValidationError("ui table part columns must be unique")
        rows: list[tuple[str, ...]] = []
        for row in self.rows:
            cells = tuple(row)
            if len(cells) != len(columns):
                raise ValidationError(
                    f"ui table part row has {len(cells)} cells for {len(columns)} columns"
                )
            if any(not isinstance(cell, str) for cell in cells):
                raise ValidationError("ui table part cells must be strings")
            rows.append(cells)
        object.__setattr__(self, "columns", columns)
        object.__setattr__(self, "rows", tuple(rows))

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UITablePart:
        payload = cls.fields_of(data)
        where = "ui table part"
        rows: list[tuple[str, ...]] = []
        for row in JsonShape.items(payload, "rows", where=where):
            rows.append(tuple(JsonShape.items({"row": row}, "row", where=f"{where}.rows")))
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            columns=tuple(JsonShape.items(payload, "columns", where=where)),
            rows=tuple(rows),
        )


@dataclass(frozen=True, kw_only=True)
class UIMediaPart(UIPart):
    """A media reference by id, never the bytes."""

    kind: ClassVar[PartKind] = PartKind.UI_MEDIA
    media_id: str
    alt: str = ""
    caption: str = ""

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.media_id:
            raise ValidationError("ui media part needs a non-empty media_id")
        if not isinstance(self.alt, str):
            raise ValidationError("ui media part alt must be a string")
        if not isinstance(self.caption, str):
            raise ValidationError("ui media part caption must be a string")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIMediaPart:
        payload = cls.fields_of(data)
        where = "ui media part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            media_id=JsonShape.text(payload, "media_id", where=where),
            alt=JsonShape.text(payload, "alt", where=where),
            caption=JsonShape.text(payload, "caption", where=where),
        )


@dataclass(frozen=True, kw_only=True)
class UIErrorPart(UIPart):
    """A failure shown to the user, with whether retrying can help."""

    kind: ClassVar[PartKind] = PartKind.UI_ERROR
    code: str
    message: str
    retryable: bool = False

    def __post_init__(self) -> None:
        super().__post_init__()
        if not self.code:
            raise ValidationError("ui error part needs a non-empty code")
        if not self.message:
            raise ValidationError("ui error part needs a non-empty message")
        if not isinstance(self.retryable, bool):
            raise ValidationError("ui error part retryable must be a boolean")

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UIErrorPart:
        payload = cls.fields_of(data)
        where = "ui error part"
        return cls(
            id=JsonShape.text(payload, "id", where=where),
            finished=JsonShape.boolean(payload, "finished", where=where),
            code=JsonShape.text(payload, "code", where=where),
            message=JsonShape.text(payload, "message", where=where),
            retryable=JsonShape.boolean(payload, "retryable", where=where),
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
    PartKind.UI_TEXT: UITextPart,
    PartKind.UI_MARKDOWN: UIMarkdownPart,
    PartKind.UI_FORM: UIFormPart,
    PartKind.UI_CONFIRM: UIConfirmPart,
    PartKind.UI_CHOICE: UIChoicePart,
    PartKind.UI_DIFF: UIDiffPart,
    PartKind.UI_TABLE: UITablePart,
    PartKind.UI_MEDIA: UIMediaPart,
    PartKind.UI_ERROR: UIErrorPart,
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
