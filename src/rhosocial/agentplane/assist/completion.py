# src/rhosocial/agentplane/assist/completion.py

"""The completion client contract, independent of any model provider.

``CompletionRequest`` carries only provider-neutral data (messages, tool
declarations, sampling knobs). An llm-center adapter translates it into a
vendor format; the client here is the protocol that adapter satisfies, paired
as ``CompletionClient`` / ``AsyncCompletionClient`` because it does I/O.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable

from ..errors import ValidationError
from .conversation import Message
from .serialization import SCHEMA_VERSION, JsonShape
from .tools import ToolSpec


@dataclass(frozen=True)
class UsageReport:
    """Token accounting for one completion, as the client reports it."""

    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0

    def __post_init__(self) -> None:
        if self.input_tokens < 0 or self.output_tokens < 0 or self.cached_tokens < 0:
            raise ValidationError("usage token counts must not be negative")
        if self.cached_tokens > self.input_tokens:
            raise ValidationError("cached tokens cannot exceed input tokens")

    @property
    def total_tokens(self) -> int:
        return self.input_tokens + self.output_tokens

    @property
    def cache_hit_rate(self) -> float:
        return self.cached_tokens / self.input_tokens if self.input_tokens else 0.0

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cached_tokens": self.cached_tokens,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> UsageReport:
        where = "usage report"
        payload = JsonShape.fields(
            data,
            {"schema_version", "input_tokens", "output_tokens", "cached_tokens"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            input_tokens=JsonShape.integer(payload, "input_tokens", where=where),
            output_tokens=JsonShape.integer(payload, "output_tokens", where=where),
            cached_tokens=JsonShape.integer(payload, "cached_tokens", where=where),
        )


@dataclass(frozen=True)
class CompletionRequest:
    """A provider-neutral request: what to say, with which tools, how."""

    messages: tuple[Message, ...]
    tools: tuple[ToolSpec, ...] = ()
    temperature: float | None = None
    max_tokens: int | None = None
    stop: tuple[str, ...] = ()
    metadata: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        messages = tuple(self.messages)
        for message in messages:
            if not isinstance(message, Message):
                raise ValidationError(f"completion messages must be Message, got {message!r}")
        object.__setattr__(self, "messages", messages)
        tools = tuple(self.tools)
        for spec in tools:
            if not isinstance(spec, ToolSpec):
                raise ValidationError(f"completion tools must be ToolSpec, got {spec!r}")
        object.__setattr__(self, "tools", tools)
        if self.temperature is not None and self.temperature < 0:
            raise ValidationError("temperature must not be negative")
        if self.max_tokens is not None and self.max_tokens <= 0:
            raise ValidationError("max_tokens must be positive when given")
        stop = tuple(self.stop)
        if any(not isinstance(item, str) or not item for item in stop):
            raise ValidationError("stop sequences must be non-empty strings")
        object.__setattr__(self, "stop", stop)
        object.__setattr__(
            self, "metadata", JsonShape.native(self.metadata, where="completion metadata")
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "messages": [message.to_json() for message in self.messages],
            "tools": [spec.to_json() for spec in self.tools],
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "stop": list(self.stop),
            "metadata": JsonShape.encode(self.metadata),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CompletionRequest:
        where = "completion request"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "messages",
                "tools",
                "temperature",
                "max_tokens",
                "stop",
                "metadata",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        temperature = payload.get("temperature")
        if temperature is not None and (
            isinstance(temperature, bool) or not isinstance(temperature, (int, float))
        ):
            raise TypeError(f"{where}.temperature must be a number or null")
        return cls(
            messages=tuple(
                Message.from_json(item)
                for item in JsonShape.items(payload, "messages", where=where)
            ),
            tools=tuple(
                ToolSpec.from_json(item) for item in JsonShape.items(payload, "tools", where=where)
            ),
            temperature=None if temperature is None else float(temperature),
            max_tokens=JsonShape.optional_integer(payload, "max_tokens", where=where),
            stop=tuple(JsonShape.items(payload, "stop", where=where)),
            metadata=JsonShape.object(payload.get("metadata"), where=f"{where}.metadata"),
        )


@dataclass(frozen=True)
class CompletionResult:
    """One completed assistant turn plus its accounting."""

    message: Message
    usage: UsageReport = field(default_factory=UsageReport)
    finish_reason: str = "stop"
    model: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.message, Message):
            raise ValidationError(
                f"completion result message must be Message, got {self.message!r}"
            )
        if not self.finish_reason:
            raise ValidationError("finish_reason must be non-empty")
        if self.model is not None and not self.model:
            raise ValidationError("model must be a non-empty string or None")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "message": self.message.to_json(),
            "usage": self.usage.to_json(),
            "finish_reason": self.finish_reason,
            "model": self.model,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> CompletionResult:
        where = "completion result"
        payload = JsonShape.fields(
            data,
            {"schema_version", "message", "usage", "finish_reason", "model"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            message=Message.from_json(payload.get("message")),
            usage=UsageReport.from_json(payload.get("usage")),
            finish_reason=JsonShape.text(payload, "finish_reason", where=where),
            model=JsonShape.optional_text(payload, "model", where=where),
        )


@runtime_checkable
class CompletionClient(Protocol):
    """Synchronous model access (a llm-center adapter satisfies this)."""

    def complete(self, request: CompletionRequest) -> CompletionResult: ...


@runtime_checkable
class AsyncCompletionClient(Protocol):
    """Asynchronous model access; same method name as the sync track."""

    async def complete(self, request: CompletionRequest) -> CompletionResult: ...
