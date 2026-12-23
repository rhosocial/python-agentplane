# src/rhosocial/agentplane/assist/ui.py

"""The UI catalog: which presentation part kinds one surface can render.

A surface (console panel, copilot, MCP client) declares a catalog, the prompt
exposes only that catalog, and a part outside it is rejected at runtime and
downgraded to text. The catalog is a value object: two catalogs with the same
kinds are equal.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from ..errors import ValidationError
from .conversation import (
    PART_TYPES,
    UI_FIELD_TYPES,
    UI_TEXT_TONES,
    PartKind,
    UIPart,
)


@dataclass(frozen=True)
class UICatalog:
    """Declared set of UI part kinds one surface can render."""

    kinds: frozenset[PartKind]

    def __post_init__(self) -> None:
        kinds = frozenset(self.kinds)
        for kind in kinds:
            if not isinstance(kind, PartKind):
                raise ValidationError(f"ui catalog kinds must be PartKind, got {kind!r}")
            if not issubclass(PART_TYPES[kind], UIPart):
                raise ValidationError(f"ui catalog kind {kind.value!r} is not a UI part kind")
        object.__setattr__(self, "kinds", kinds)

    def supports(self, kind: PartKind) -> bool:
        """Whether this surface may render ``kind``."""
        return kind in self.kinds

    def prompt_fragment(self) -> str:
        """The catalog as the model sees it: allowed kinds and field shapes."""
        if not self.kinds:
            return "No UI parts can be rendered on this surface."
        lines = ["UI parts this surface can render (use only these kinds):"]
        for kind in PartKind:
            if kind not in self.kinds:
                continue
            shapes = ", ".join(f"{item.name}: {item.type}" for item in fields(PART_TYPES[kind]))
            lines.append(f"- {kind.value}: {shapes}")
        if PartKind.UI_FORM in self.kinds:
            allowed = ", ".join(sorted(UI_FIELD_TYPES))
            lines.append(f"UIField: name: str, label: str, field_type: str (one of {allowed})")
        if PartKind.UI_CHOICE in self.kinds:
            lines.append("UIOption: value: str, label: str")
        if PartKind.UI_TEXT in self.kinds:
            allowed = ", ".join(sorted(UI_TEXT_TONES))
            lines.append(f"ui_text tone: str (one of {allowed})")
        return "\n".join(lines)
