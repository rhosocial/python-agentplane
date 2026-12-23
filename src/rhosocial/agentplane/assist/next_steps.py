# src/rhosocial/agentplane/assist/next_steps.py

"""Next-step prompt candidates: the contract, its bounds and the deterministic port.

After a successful answer a console may offer a few follow-up prompts ("continue
expanding", "tighten", "check accessibility", "outline") that the reader clicks
instead of typing. A candidate is data: a short label, the prompt a click would
send, the command it corresponds to (if any) and who produced it.

The set is a bounded view, not a stream: at most :attr:`NextStepSet.MAX_SUGGESTIONS`
entries, de-duplicated by prompt, in the producer's order. Labels are translation
keys (normally ``CommandSpec.label_key``), never English text baked into the
framework; the surface translates them. Candidates are untrusted text -- clicking
one is the reader's decision, and the prompt then enters the conversation like any
typed message.

``DeterministicNextStepProvider`` derives candidates from the enabled command
catalogue and the session facts: zero cost, no model. A rule decides which
command is worth proposing for which fact, so the framework ships no rule
catalogue -- a rule is a domain decision, exactly like a command declaration.
A model-backed provider implements the same port.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import Enum
from typing import Any, ClassVar, Protocol, runtime_checkable

from ..errors import ValidationError
from .commands import CommandRegistry
from .serialization import SCHEMA_VERSION, JsonShape


class NextStepSource(str, Enum):
    """Who produced a candidate: a local rule, or a model."""

    DETERMINISTIC = "deterministic"
    MODEL = "model"


@dataclass(frozen=True)
class NextStepSuggestion:
    """One follow-up the reader may click.

    ``label`` is the chip's translation key (or short text), ``prompt`` the
    message a click would send, ``command_id`` the catalogue command it maps to
    when one does, and ``source`` who produced it. Both text fields are bounded
    and the label is one line: a chip is a small, plain-text control.
    """

    MAX_LABEL_CHARS: ClassVar[int] = 80
    MAX_PROMPT_CHARS: ClassVar[int] = 500
    MAX_COMMAND_ID_CHARS: ClassVar[int] = 128

    label: str
    prompt: str
    command_id: str | None = None
    source: NextStepSource = NextStepSource.DETERMINISTIC

    def __post_init__(self) -> None:
        self.check_label(self.label)
        self.check_prompt(self.prompt)
        if self.command_id is not None:
            if not isinstance(self.command_id, str) or not self.command_id:
                raise ValidationError("next step command_id must be non-empty text or None")
            if len(self.command_id) > self.MAX_COMMAND_ID_CHARS:
                raise ValidationError(
                    f"next step command_id carries at most {self.MAX_COMMAND_ID_CHARS} characters"
                )
        if not isinstance(self.source, NextStepSource):
            raise ValidationError(f"next step source must be a NextStepSource, got {self.source!r}")

    @classmethod
    def check_label(cls, label: str) -> str:
        """Require a non-empty, single-line label within the bound."""
        if not isinstance(label, str) or not label:
            raise ValidationError("next step label must be non-empty text")
        if len(label) > cls.MAX_LABEL_CHARS:
            raise ValidationError(
                f"next step label carries at most {cls.MAX_LABEL_CHARS} characters"
            )
        if any(ord(character) < 32 or ord(character) == 127 for character in label):
            raise ValidationError("next step label must be one line without control characters")
        return label

    @classmethod
    def check_prompt(cls, prompt: str) -> str:
        """Require non-empty prompt text within the bound, without NUL characters."""
        if not isinstance(prompt, str) or not prompt:
            raise ValidationError("next step prompt must be non-empty text")
        if len(prompt) > cls.MAX_PROMPT_CHARS:
            raise ValidationError(
                f"next step prompt carries at most {cls.MAX_PROMPT_CHARS} characters"
            )
        if "\x00" in prompt:
            raise ValidationError("next step prompt must not contain NUL characters")
        return prompt

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "label": self.label,
            "prompt": self.prompt,
            "command_id": self.command_id,
            "source": self.source.value,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> NextStepSuggestion:
        where = "next step suggestion"
        payload = JsonShape.fields(
            data,
            {"schema_version", "label", "prompt", "command_id", "source"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            label=JsonShape.text(payload, "label", where=where),
            prompt=JsonShape.text(payload, "prompt", where=where),
            command_id=JsonShape.optional_text(payload, "command_id", where=where),
            source=NextStepSource(JsonShape.text(payload, "source", where=where)),
        )


@dataclass(frozen=True)
class NextStepSet:
    """The bounded candidates of one turn: at most four, unique by prompt.

    Construction normalises instead of refusing: the first occurrence of a
    prompt wins (keeping its label and command), later duplicates are dropped,
    and anything past :attr:`MAX_SUGGESTIONS` is cut. An empty set is valid --
    an error turn or a catalogue without matching commands produces exactly
    that.
    """

    MAX_SUGGESTIONS: ClassVar[int] = 4

    suggestions: tuple[NextStepSuggestion, ...] = ()

    def __post_init__(self) -> None:
        kept: list[NextStepSuggestion] = []
        seen: set[str] = set()
        for suggestion in self.suggestions:
            if not isinstance(suggestion, NextStepSuggestion):
                raise ValidationError(
                    f"next step set holds NextStepSuggestion values, got {suggestion!r}"
                )
            if suggestion.prompt in seen:
                continue
            seen.add(suggestion.prompt)
            if len(kept) < self.MAX_SUGGESTIONS:
                kept.append(suggestion)
        object.__setattr__(self, "suggestions", tuple(kept))

    def __len__(self) -> int:
        return len(self.suggestions)

    def labels(self) -> tuple[str, ...]:
        """The chip labels, in order."""
        return tuple(suggestion.label for suggestion in self.suggestions)

    def prompts(self) -> tuple[str, ...]:
        """The messages a click would send, in order."""
        return tuple(suggestion.prompt for suggestion in self.suggestions)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "suggestions": [suggestion.to_json() for suggestion in self.suggestions],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> NextStepSet:
        where = "next step set"
        payload = JsonShape.fields(data, {"schema_version", "suggestions"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            suggestions=tuple(
                NextStepSuggestion.from_json(item)
                for item in JsonShape.items(payload, "suggestions", where=where)
            )
        )


@dataclass(frozen=True)
class NextStepContext:
    """The session facts a provider may use, each bounded.

    ``block_count`` counts the structured blocks of the document in view,
    ``enabled_command_ids`` is the session's enabled subset of the catalogue,
    and ``long_session`` is the application's own "this conversation is long"
    judgement -- the framework does not pick a threshold.
    """

    MAX_ENABLED_COMMANDS: ClassVar[int] = 256
    MAX_BLOCKS: ClassVar[int] = 100_000

    has_messages: bool = False
    last_turn_succeeded: bool = False
    block_count: int = 0
    has_tools: bool = False
    enabled_command_ids: frozenset[str] = frozenset()
    long_session: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.has_messages, bool):
            raise ValidationError("next step context has_messages must be a boolean")
        if not isinstance(self.last_turn_succeeded, bool):
            raise ValidationError("next step context last_turn_succeeded must be a boolean")
        if not isinstance(self.has_tools, bool):
            raise ValidationError("next step context has_tools must be a boolean")
        if not isinstance(self.long_session, bool):
            raise ValidationError("next step context long_session must be a boolean")
        if isinstance(self.block_count, bool) or not isinstance(self.block_count, int):
            raise ValidationError("next step context block_count must be an integer")
        if self.block_count < 0 or self.block_count > self.MAX_BLOCKS:
            raise ValidationError(
                f"next step context block_count must be between 0 and {self.MAX_BLOCKS}"
            )
        if isinstance(self.enabled_command_ids, str):
            raise ValidationError("next step context enabled_command_ids must not be a string")
        ids = frozenset(self.enabled_command_ids)
        if len(ids) > self.MAX_ENABLED_COMMANDS:
            raise ValidationError(
                f"next step context carries at most {self.MAX_ENABLED_COMMANDS} command ids"
            )
        for command_id in ids:
            if not isinstance(command_id, str) or not command_id:
                raise ValidationError("next step context command ids must be non-empty strings")
            if len(command_id) > NextStepSuggestion.MAX_COMMAND_ID_CHARS:
                raise ValidationError(
                    f"next step context command ids carry at most "
                    f"{NextStepSuggestion.MAX_COMMAND_ID_CHARS} characters"
                )
        object.__setattr__(self, "enabled_command_ids", ids)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "has_messages": self.has_messages,
            "last_turn_succeeded": self.last_turn_succeeded,
            "block_count": self.block_count,
            "has_tools": self.has_tools,
            "enabled_command_ids": sorted(self.enabled_command_ids),
            "long_session": self.long_session,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> NextStepContext:
        where = "next step context"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "has_messages",
                "last_turn_succeeded",
                "block_count",
                "has_tools",
                "enabled_command_ids",
                "long_session",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            has_messages=JsonShape.boolean(payload, "has_messages", where=where),
            last_turn_succeeded=JsonShape.boolean(payload, "last_turn_succeeded", where=where),
            block_count=JsonShape.integer(payload, "block_count", where=where),
            has_tools=JsonShape.boolean(payload, "has_tools", where=where),
            enabled_command_ids=frozenset(
                JsonShape.items(payload, "enabled_command_ids", where=where)
            ),
            long_session=JsonShape.boolean(payload, "long_session", where=where),
        )


class NextStepTrigger(str, Enum):
    """The session fact that makes a rule relevant.

    ``ANSWERED`` is the baseline: a successful answer exists. The others name
    one further fact; the provider always checks the successful-answer gate
    first, so a trigger never proposes after an error turn.
    """

    ANSWERED = "answered"
    LONG_SESSION = "long_session"
    BLOCKS = "blocks"
    TOOLS = "tools"

    def matches(self, context: NextStepContext) -> bool:
        """Whether this fact holds for *context*."""
        if not isinstance(context, NextStepContext):
            raise ValidationError(f"a trigger matches a NextStepContext, got {context!r}")
        if self is NextStepTrigger.ANSWERED:
            return context.has_messages and context.last_turn_succeeded
        if self is NextStepTrigger.LONG_SESSION:
            return context.long_session
        if self is NextStepTrigger.BLOCKS:
            return context.block_count > 0
        return context.has_tools


@dataclass(frozen=True)
class NextStepRule:
    """One deterministic candidate: propose ``command_id`` when ``trigger`` holds.

    The label is not here: it is always the command's ``label_key``, so a rule
    can never ship English text as a chip. ``prompt`` is the server-owned
    message a click sends, and the command catalogue is the only source of ids.
    """

    command_id: str
    trigger: NextStepTrigger
    prompt: str

    def __post_init__(self) -> None:
        if not isinstance(self.command_id, str) or not self.command_id:
            raise ValidationError("next step rule needs a non-empty command_id")
        if len(self.command_id) > NextStepSuggestion.MAX_COMMAND_ID_CHARS:
            raise ValidationError(
                f"next step rule command_id carries at most "
                f"{NextStepSuggestion.MAX_COMMAND_ID_CHARS} characters"
            )
        if not isinstance(self.trigger, NextStepTrigger):
            raise ValidationError("next step rule trigger must be a NextStepTrigger")
        NextStepSuggestion.check_prompt(self.prompt)


@runtime_checkable
class NextStepProvider(Protocol):
    """Produces the candidates of one turn; a model-backed provider implements this too.

    The method is asynchronous because every non-trivial provider does I/O (a
    model call, a stored follow-up list); a deterministic provider answers
    without awaiting anything and keeps the same signature.
    """

    async def suggest(self, context: NextStepContext) -> NextStepSet: ...


@dataclass(frozen=True)
class DeterministicNextStepProvider:
    """Derives candidates from the enabled command catalogue and session facts.

    A rule proposes its command only when the command is declared in the
    registry *and* enabled in the context, so the provider can never name a
    command the session cannot run. No messages or a failed last turn yield the
    empty set. The output order is the rule order, and the same inputs always
    yield the same set.
    """

    registry: CommandRegistry
    rules: tuple[NextStepRule, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.registry, CommandRegistry):
            raise ValidationError(
                f"deterministic next steps need a CommandRegistry, got {self.registry!r}"
            )
        rules = tuple(self.rules)
        for rule in rules:
            if not isinstance(rule, NextStepRule):
                raise ValidationError(
                    f"deterministic next step rules must be NextStepRule, got {rule!r}"
                )
        object.__setattr__(self, "rules", rules)

    async def suggest(self, context: NextStepContext) -> NextStepSet:
        """The rules whose command is declared and enabled, in rule order."""
        if not isinstance(context, NextStepContext):
            raise ValidationError(f"next steps are derived from a NextStepContext, got {context!r}")
        if not context.has_messages or not context.last_turn_succeeded:
            return NextStepSet()
        suggestions: list[NextStepSuggestion] = []
        for rule in self.rules:
            if not rule.trigger.matches(context):
                continue
            command = self.registry.find(rule.command_id)
            if command is None or command.id not in context.enabled_command_ids:
                continue
            suggestions.append(
                NextStepSuggestion(
                    label=command.label_key,
                    prompt=rule.prompt,
                    command_id=command.id,
                    source=NextStepSource.DETERMINISTIC,
                )
            )
        return NextStepSet(suggestions=tuple(suggestions))
