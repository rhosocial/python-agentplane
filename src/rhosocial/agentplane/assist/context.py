# src/rhosocial/agentplane/assist/context.py

"""Context accounting and the trimming plan (pure computation, no model calls).

A plan groups its segments by ``stable``: the stable prefix must be
byte-for-byte reproducible so a provider's prompt cache can hit it, and only
the tail may change between turns. Trimming is ordered: old tool results are
elided first, then the oldest stable messages, then tail messages -- the newest
message is never dropped.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol, runtime_checkable

from ..errors import ValidationError
from .completion import UsageReport
from .conversation import Message, PartKind
from .serialization import SCHEMA_VERSION, JsonShape


@dataclass(frozen=True)
class ContextSegment:
    """One attributable slice of a prompt.

    ``kind`` is the source category (part kind, ``"summary"`` or an
    application-defined label); ``source_id`` identifies the source; ``stable``
    says whether the segment belongs to the cacheable prefix.
    """

    kind: str
    source_id: str
    tokens: int
    stable: bool = False

    def __post_init__(self) -> None:
        if not self.kind:
            raise ValidationError("context segment needs a non-empty kind")
        if not self.source_id:
            raise ValidationError("context segment needs a non-empty source_id")
        if self.tokens < 0:
            raise ValidationError("context segment tokens must not be negative")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "kind": self.kind,
            "source_id": self.source_id,
            "tokens": self.tokens,
            "stable": self.stable,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ContextSegment:
        where = "context segment"
        payload = JsonShape.fields(
            data, {"schema_version", "kind", "source_id", "tokens", "stable"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            kind=JsonShape.text(payload, "kind", where=where),
            source_id=JsonShape.text(payload, "source_id", where=where),
            tokens=JsonShape.integer(payload, "tokens", where=where),
            stable=JsonShape.boolean(payload, "stable", where=where),
        )


@dataclass(frozen=True)
class ContextUsage:
    """Where a prompt's tokens went, against a budget, with cache accounting."""

    segments: tuple[ContextSegment, ...]
    budget: int
    cached_tokens: int = 0

    def __post_init__(self) -> None:
        segments = tuple(self.segments)
        for segment in segments:
            if not isinstance(segment, ContextSegment):
                raise ValidationError(
                    f"context usage segments must be ContextSegment, got {segment!r}"
                )
        object.__setattr__(self, "segments", segments)
        if self.budget < 0:
            raise ValidationError("context usage budget must not be negative")
        if self.cached_tokens < 0:
            raise ValidationError("cached tokens must not be negative")
        if self.cached_tokens > self.used_tokens:
            raise ValidationError("cached tokens cannot exceed used tokens")

    @property
    def used_tokens(self) -> int:
        return sum(segment.tokens for segment in self.segments)

    @property
    def stable_tokens(self) -> int:
        return sum(segment.tokens for segment in self.segments if segment.stable)

    @property
    def remaining_tokens(self) -> int:
        return max(self.budget - self.used_tokens, 0)

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_tokens / self.used_tokens if self.used_tokens else 0.0

    @property
    def utilization(self) -> float:
        return self.used_tokens / self.budget if self.budget else 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "segments": [segment.to_json() for segment in self.segments],
            "budget": self.budget,
            "cached_tokens": self.cached_tokens,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ContextUsage:
        where = "context usage"
        payload = JsonShape.fields(
            data, {"schema_version", "segments", "budget", "cached_tokens"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            segments=tuple(
                ContextSegment.from_json(item)
                for item in JsonShape.items(payload, "segments", where=where)
            ),
            budget=JsonShape.integer(payload, "budget", where=where),
            cached_tokens=JsonShape.integer(payload, "cached_tokens", where=where),
        )


@dataclass(frozen=True)
class TurnUsage:
    """One turn's increment and the running total, cache included."""

    turn: int
    delta: UsageReport
    total: UsageReport

    def __post_init__(self) -> None:
        if self.turn < 0:
            raise ValidationError("turn number must not be negative")
        if not isinstance(self.delta, UsageReport) or not isinstance(self.total, UsageReport):
            raise ValidationError("turn usage needs UsageReport values")

    @property
    def cached_tokens(self) -> int:
        return self.delta.cached_tokens

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "turn": self.turn,
            "delta": self.delta.to_json(),
            "total": self.total.to_json(),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnUsage:
        where = "turn usage"
        payload = JsonShape.fields(data, {"schema_version", "turn", "delta", "total"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            turn=JsonShape.integer(payload, "turn", where=where),
            delta=UsageReport.from_json(payload.get("delta")),
            total=UsageReport.from_json(payload.get("total")),
        )


@runtime_checkable
class TokenCounter(Protocol):
    """Counts tokens for text; the implementation owns the tokenizer choice."""

    def count(self, text: str) -> int: ...


@dataclass(frozen=True)
class ContextPlan:
    """A budgeted prompt split into its stable prefix and its variable tail.

    ``stable`` and ``tail`` preserve input order; ``dropped`` lists what the
    trimmers omitted, in original order. ``stable_prefix_json`` is the
    reproducible prefix a cache key can be built from.
    """

    stable: tuple[ContextSegment, ...] = ()
    tail: tuple[ContextSegment, ...] = ()
    dropped: tuple[ContextSegment, ...] = ()
    max_tokens: int = 0

    def __post_init__(self) -> None:
        object.__setattr__(self, "stable", tuple(self.stable))
        object.__setattr__(self, "tail", tuple(self.tail))
        object.__setattr__(self, "dropped", tuple(self.dropped))
        if self.max_tokens < 0:
            raise ValidationError("context plan max_tokens must not be negative")

    @property
    def segments(self) -> tuple[ContextSegment, ...]:
        return self.stable + self.tail

    @property
    def total_tokens(self) -> int:
        return sum(segment.tokens for segment in self.segments)

    @property
    def fits(self) -> bool:
        return self.total_tokens <= self.max_tokens

    def stable_prefix_json(self) -> str:
        """The stable prefix as canonical JSON: same input, same bytes."""
        return JsonShape.canonical([segment.to_json() for segment in self.stable])

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "max_tokens": self.max_tokens,
            "stable": [segment.to_json() for segment in self.stable],
            "tail": [segment.to_json() for segment in self.tail],
            "dropped": [segment.to_json() for segment in self.dropped],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> ContextPlan:
        where = "context plan"
        payload = JsonShape.fields(
            data,
            {"schema_version", "max_tokens", "stable", "tail", "dropped"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            stable=tuple(
                ContextSegment.from_json(item)
                for item in JsonShape.items(payload, "stable", where=where)
            ),
            tail=tuple(
                ContextSegment.from_json(item)
                for item in JsonShape.items(payload, "tail", where=where)
            ),
            dropped=tuple(
                ContextSegment.from_json(item)
                for item in JsonShape.items(payload, "dropped", where=where)
            ),
            max_tokens=JsonShape.integer(payload, "max_tokens", where=where),
        )


@dataclass(frozen=True)
class ContextBudget:
    """How much prompt to keep, and the trimming policy that keeps it.

    ``plan`` needs a ``TokenCounter``: the core must not guess a tokenizer, and
    it never calls a model. The summary is the compressed prefix and is kept
    last; the newest message is never dropped.
    """

    max_tokens: int
    recent_messages: int = 8
    keep_tool_results: int = 2

    def __post_init__(self) -> None:
        if self.max_tokens <= 0:
            raise ValidationError("context budget max_tokens must be positive")
        if self.recent_messages < 1:
            raise ValidationError("context budget keeps at least the newest message")
        if self.keep_tool_results < 0:
            raise ValidationError("context budget keep_tool_results must not be negative")

    def plan(
        self,
        messages: Sequence[Message],
        summary: str | None = None,
        *,
        counter: TokenCounter,
    ) -> ContextPlan:
        ordered = tuple(messages)
        for message in ordered:
            if not isinstance(message, Message):
                raise ValidationError(f"context planner needs Message, got {message!r}")
        if not isinstance(counter, TokenCounter):
            raise ValidationError("context planner needs a TokenCounter")
        stable_count = max(len(ordered) - self.recent_messages, 0)
        segments: list[ContextSegment] = []
        final: list[bool] = []
        if summary:
            segments.append(
                ContextSegment(
                    kind="summary",
                    source_id="summary",
                    tokens=counter.count(summary),
                    stable=True,
                )
            )
            final.append(False)
        for index, message in enumerate(ordered):
            is_final = index == len(ordered) - 1
            for part_index, part in enumerate(message.parts):
                segments.append(
                    ContextSegment(
                        kind=part.kind.value,
                        source_id=part.id or f"message-{index}.part-{part_index}",
                        tokens=counter.count(JsonShape.canonical(part)),
                        stable=index < stable_count,
                    )
                )
                final.append(is_final)

        dropped = [False] * len(segments)
        tool_results = [
            index
            for index, segment in enumerate(segments)
            if segment.kind == PartKind.TOOL_RESULT.value
        ]
        excess = max(len(tool_results) - self.keep_tool_results, 0)
        for index in tool_results[:excess]:
            dropped[index] = True
        running = sum(
            segment.tokens for index, segment in enumerate(segments) if not dropped[index]
        )

        stable_candidates = [
            index
            for index, segment in enumerate(segments)
            if segment.stable and not dropped[index] and segment.kind != "summary"
        ]
        for index in stable_candidates:
            if running <= self.max_tokens:
                break
            dropped[index] = True
            running -= segments[index].tokens

        tail_candidates = [
            index
            for index, segment in enumerate(segments)
            if not segment.stable and not dropped[index] and not final[index]
        ]
        for index in tail_candidates:
            if running <= self.max_tokens:
                break
            dropped[index] = True
            running -= segments[index].tokens

        kept = [segment for index, segment in enumerate(segments) if not dropped[index]]
        return ContextPlan(
            stable=tuple(segment for segment in kept if segment.stable),
            tail=tuple(segment for segment in kept if not segment.stable),
            dropped=tuple(segment for index, segment in enumerate(segments) if dropped[index]),
            max_tokens=self.max_tokens,
        )
