# apps/console/src/rhosocial/agentplane_console/assistant.py

"""The console's assistant panel: what it renders and what it degrades.

The panel shows typed parts, never event payloads. A ``UIPart`` whose kind the
console renders goes to the shared ``ui_part`` macro; a UI kind outside the
catalog is downgraded to a text part, so a richer part from a newer model still
reaches the operator as words; any other part keeps the panel's plain rendering.

The catalog is the panel's declaration of capability. The console has no
markdown renderer and no media id-to-URL resolver, so ``ui_markdown`` and
``ui_media`` are outside it: they arrive as their text, which is what the panel
can honour without pretending to more.

The panel is a rendering surface only. It has no action handler, so a form or
confirm part is displayed with the action it was produced with; wiring that
action to a console route belongs to the integration that feeds the panel.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import ClassVar

from rhosocial.agentplane.assist import (
    MessagePart,
    PartKind,
    ReasoningPart,
    SummaryPart,
    TextPart,
    UICatalog,
    UIChoicePart,
    UIConfirmPart,
    UIDiffPart,
    UIErrorPart,
    UIFormPart,
    UIMarkdownPart,
    UIMediaPart,
    UIPart,
    UITablePart,
    UITextPart,
)

__all__ = ["ConsoleAssistantPanel", "ConsolePanelPart", "ConsoleUIParts"]


@dataclass(frozen=True)
class ConsoleUIParts:
    """The console panel's catalog and the text one part outside it becomes."""

    #: The kinds the panel renders through the shared macros. Markdown and
    #: media are left out: the console renders neither, so text is honest.
    CATALOG: ClassVar[UICatalog] = UICatalog(
        kinds=frozenset(
            {
                PartKind.UI_TEXT,
                PartKind.UI_FORM,
                PartKind.UI_CONFIRM,
                PartKind.UI_CHOICE,
                PartKind.UI_DIFF,
                PartKind.UI_TABLE,
                PartKind.UI_ERROR,
            }
        )
    )

    @classmethod
    def admitted(cls, part: UIPart) -> UIPart:
        """``part`` when the panel renders its kind, else its text downgrade."""
        if cls.CATALOG.supports(part.kind):
            return part
        return UITextPart(
            id=part.id,
            text=cls.text_of(part),
            tone="notice",
            finished=part.finished,
        )

    @classmethod
    def text_of(cls, part: UIPart) -> str:
        """The plain text a part outside the catalog degrades to."""
        if isinstance(part, UITextPart):
            return part.text
        if isinstance(part, UIMarkdownPart):
            return part.markdown
        if isinstance(part, UIFormPart):
            return part.title
        if isinstance(part, (UIConfirmPart, UIChoicePart)):
            return part.prompt
        if isinstance(part, UIDiffPart):
            return part.label or part.after or part.before
        if isinstance(part, UITablePart):
            return "\n".join((" | ".join(part.columns), *(" | ".join(row) for row in part.rows)))
        if isinstance(part, UIMediaPart):
            return part.alt or part.media_id
        if isinstance(part, UIErrorPart):
            return f"{part.code}: {part.message}"
        return ""


@dataclass(frozen=True)
class ConsolePanelPart:
    """One item of the panel: a UI part the macro renders, or plain text."""

    kind: str
    text: str = ""
    ui: UIPart | None = None

    @classmethod
    def of(cls, part: MessagePart) -> ConsolePanelPart:
        """The panel's item for one part: a catalog-admitted UI part or text."""
        if isinstance(part, UIPart):
            admitted = ConsoleUIParts.admitted(part)
            return cls(kind=admitted.kind.value, ui=admitted)
        return cls(kind=part.kind.value, text=cls.prose_of(part))

    @classmethod
    def prose_of(cls, part: MessagePart) -> str:
        """The words a non-UI part already carries, and nothing more.

        The panel does not derive prose from a tool call, a change card or a
        file reference: those belong to the surface that renders them, and an
        empty body is better than an invented sentence.
        """
        if isinstance(part, (TextPart, ReasoningPart, SummaryPart)):
            return part.text
        return ""


@dataclass(frozen=True)
class ConsoleAssistantPanel:
    """The panel's items: one per part id, the last update winning."""

    parts: tuple[ConsolePanelPart, ...] = ()

    @classmethod
    def of(cls, parts: Iterable[MessagePart]) -> ConsoleAssistantPanel:
        """The panel a part sequence becomes, in first-seen order."""
        shown: dict[str, ConsolePanelPart] = {}
        for part in parts:
            shown[part.id] = ConsolePanelPart.of(part)
        return cls(parts=tuple(shown.values()))
