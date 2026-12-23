# src/rhosocial/agentplane/assist/tools/calendar_tool.py

"""Deterministic calendar arithmetic over an injected clock.

Supported operations: now, shift by days/hours, weekday, parse/format ISO
8601, and the difference between two instants. Nothing here touches the
network; the only ambient input is the :class:`Clock` the application injects.
Naive ISO text is interpreted in the tool's timezone when one is configured.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from enum import Enum
from typing import Any, ClassVar, Protocol, runtime_checkable

from ...errors import ValidationError
from ..serialization import JsonShape
from .contracts import ToolCall, ToolOutcome, ToolSpec


@runtime_checkable
class Clock(Protocol):
    """The time source; injected so calendar answers are reproducible."""

    def now(self, tz: tzinfo | None = None) -> datetime: ...


@dataclass(frozen=True)
class SystemClock:
    """The real clock: the operating system's current time."""

    def now(self, tz: tzinfo | None = None) -> datetime:
        return datetime.now(tz)


@dataclass(frozen=True)
class FixedClock:
    """A clock frozen at one instant, for tests and deterministic replays."""

    instant: datetime

    def now(self, tz: tzinfo | None = None) -> datetime:
        if tz is None:
            return self.instant
        if self.instant.tzinfo is None:
            return self.instant.replace(tzinfo=tz)
        return self.instant.astimezone(tz)


class CalendarError(ValidationError):
    """The calendar request is malformed or outside the supported range."""

    code = "calendar_error"


class CalendarOperation(str, Enum):
    """The calendar operations the tool understands."""

    NOW = "now"
    SHIFT = "shift"
    WEEKDAY = "weekday"
    PARSE = "parse"
    FORMAT = "format"
    DIFFERENCE = "difference"


@dataclass(frozen=True)
class CalendarInput:
    """Typed calendar arguments; each operation validates its own fields."""

    operation: CalendarOperation
    at: str | None = None
    other: str | None = None
    days: int = 0
    hours: int = 0

    MAX_DAYS: ClassVar[int] = 36500
    MAX_HOURS: ClassVar[int] = 876000
    MAX_ISO_CHARS: ClassVar[int] = 64

    def __post_init__(self) -> None:
        if not isinstance(self.operation, CalendarOperation):
            raise CalendarError(f"unknown calendar operation: {self.operation!r}")
        if abs(self.days) > self.MAX_DAYS:
            raise CalendarError(f"days must be within +/-{self.MAX_DAYS}")
        if abs(self.hours) > self.MAX_HOURS:
            raise CalendarError(f"hours must be within +/-{self.MAX_HOURS}")
        for value in (self.at, self.other):
            if value is not None and len(value) > self.MAX_ISO_CHARS:
                raise CalendarError(f"ISO text exceeds {self.MAX_ISO_CHARS} characters")
        if self.operation is CalendarOperation.NOW:
            if self.at is not None or self.other is not None or self.days or self.hours:
                raise CalendarError("now takes no arguments")
        if self.operation in (CalendarOperation.PARSE, CalendarOperation.FORMAT):
            if self.at is None:
                raise CalendarError(f"{self.operation.value} needs at")
        if self.operation is CalendarOperation.DIFFERENCE:
            if self.at is None or self.other is None:
                raise CalendarError("difference needs at and other")

    @classmethod
    def from_arguments(cls, arguments: Mapping[str, Any]) -> CalendarInput:
        where = "calendar arguments"
        payload = JsonShape.fields(
            arguments, {"operation"}, {"at", "other", "days", "hours"}, where=where
        )
        try:
            operation = CalendarOperation(JsonShape.text(payload, "operation", where=where))
        except ValueError as exc:
            raise CalendarError(f"unknown calendar operation: {exc}") from exc
        return cls(
            operation=operation,
            at=JsonShape.optional_text(payload, "at", where=where),
            other=JsonShape.optional_text(payload, "other", where=where),
            days=JsonShape.optional_integer(payload, "days", where=where) or 0,
            hours=JsonShape.optional_integer(payload, "hours", where=where) or 0,
        )


@dataclass(frozen=True)
class CalendarResult:
    """The typed answer of one calendar operation."""

    operation: CalendarOperation
    iso: str
    weekday: str
    date: str
    time: str
    offset: str
    days: int | None = None
    seconds: float | None = None

    WEEKDAYS: ClassVar[tuple[str, ...]] = (
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
    )

    @classmethod
    def for_instant(
        cls,
        operation: CalendarOperation,
        instant: datetime,
        *,
        days: int | None = None,
        seconds: float | None = None,
    ) -> CalendarResult:
        return cls(
            operation=operation,
            iso=instant.isoformat(),
            weekday=cls.WEEKDAYS[instant.weekday()],
            date=instant.date().isoformat(),
            time=instant.time().isoformat(),
            offset=instant.strftime("%z"),
            days=days,
            seconds=seconds,
        )

    def render(self) -> str:
        if self.operation is CalendarOperation.DIFFERENCE:
            return f"{self.iso}: difference {self.days} day(s), {self.seconds} second(s)"
        return f"{self.iso} ({self.weekday})"

    def to_json(self) -> dict[str, Any]:
        return {
            "operation": self.operation.value,
            "iso": self.iso,
            "weekday": self.weekday,
            "date": self.date,
            "time": self.time,
            "offset": self.offset,
            "days": self.days,
            "seconds": self.seconds,
        }


@dataclass(frozen=True)
class CalendarEngine:
    """Track-neutral calendar arithmetic over an injected clock.

    ``timezone`` is an optional ``tzinfo`` (``datetime.timezone.utc`` or a
    ``zoneinfo.ZoneInfo``) used for "now" and to interpret naive ISO text.
    It holds no track: ``execute`` is the only method each twin adds, so the
    sync and async tools share this engine instead of calling one another.
    """

    clock: Clock
    timezone: tzinfo | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.clock, Clock):
            raise CalendarError("calendar tool needs a Clock")

    @classmethod
    def tool_spec(cls) -> ToolSpec:
        return ToolSpec(
            name="calendar",
            description=(
                "Calendar arithmetic with no network access: now, shift by days/hours, "
                "weekday, parse/format ISO 8601, and the difference between two instants."
            ),
            schema={
                "type": "object",
                "properties": {
                    "operation": {
                        "type": "string",
                        "enum": [operation.value for operation in CalendarOperation],
                    },
                    "at": {
                        "type": "string",
                        "description": "ISO 8601 instant; defaults to now where allowed.",
                    },
                    "other": {
                        "type": "string",
                        "description": "The second instant for difference.",
                    },
                    "days": {
                        "type": "integer",
                        "minimum": -CalendarInput.MAX_DAYS,
                        "maximum": CalendarInput.MAX_DAYS,
                    },
                    "hours": {
                        "type": "integer",
                        "minimum": -CalendarInput.MAX_HOURS,
                        "maximum": CalendarInput.MAX_HOURS,
                    },
                },
                "required": ["operation"],
                "additionalProperties": False,
            },
            required_scope="assist.tools:call",
        )

    @property
    def spec(self) -> ToolSpec:
        return self.tool_spec()

    def now(self) -> datetime:
        return self.clock.now(self.timezone)

    def instant(self, text: str | None) -> datetime:
        """Parse ISO text; ``None`` means now."""
        if text is None:
            return self.now()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise CalendarError(f"not an ISO 8601 instant: {text!r}") from exc
        if parsed.tzinfo is None and self.timezone is not None:
            return parsed.replace(tzinfo=self.timezone)
        return parsed

    def shift(self, at: str | None, *, days: int = 0, hours: int = 0) -> datetime:
        return self.instant(at) + timedelta(days=days, hours=hours)

    def format_instant(self, text: str) -> datetime:
        """Parse then re-render; aware instants move to the tool timezone."""
        parsed = self.instant(text)
        if self.timezone is not None and parsed.tzinfo is not None:
            return parsed.astimezone(self.timezone)
        return parsed

    def difference(self, first: str, second: str) -> timedelta:
        start = self.instant(first)
        end = self.instant(second)
        if (start.tzinfo is None) != (end.tzinfo is None):
            raise CalendarError("both instants must be naive or both aware")
        return end - start

    def answer(self, request: CalendarInput) -> CalendarResult:
        operation = request.operation
        if operation is CalendarOperation.NOW:
            return CalendarResult.for_instant(operation, self.now())
        if operation is CalendarOperation.SHIFT:
            return CalendarResult.for_instant(
                operation, self.shift(request.at, days=request.days, hours=request.hours)
            )
        if operation is CalendarOperation.WEEKDAY:
            return CalendarResult.for_instant(operation, self.instant(request.at))
        if operation is CalendarOperation.PARSE:
            return CalendarResult.for_instant(operation, self.instant(request.at))
        if operation is CalendarOperation.FORMAT:
            return CalendarResult.for_instant(operation, self.format_instant(str(request.at)))
        delta = self.difference(str(request.at), str(request.other))
        return CalendarResult.for_instant(
            operation,
            self.instant(request.other),
            days=delta.days,
            seconds=delta.total_seconds(),
        )

    def outcome(self, call: ToolCall) -> ToolOutcome:
        """Answer one call; a malformed request is a failed outcome, not a raise."""
        try:
            request = CalendarInput.from_arguments(call.arguments)
            result = self.answer(request)
        except (CalendarError, ValueError, TypeError) as exc:
            return ToolOutcome.failed(str(exc))
        return ToolOutcome.ok(result.render(), data=result.to_json())


class CalendarTool(CalendarEngine):
    """The calendar as a synchronous tool executor.

    It adds only the sync ``execute``; every calendar operation is the
    shared :class:`CalendarEngine`'s.
    """

    def execute(self, call: ToolCall) -> ToolOutcome:
        return self.outcome(call)


class AsyncCalendarTool(CalendarEngine):
    """The asynchronous twin of :class:`CalendarTool`: same public methods."""

    async def execute(self, call: ToolCall) -> ToolOutcome:
        return self.outcome(call)
