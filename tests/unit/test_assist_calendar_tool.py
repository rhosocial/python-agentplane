# tests/unit/test_assist_calendar_tool.py
"""Calendar arithmetic over a frozen clock: no network, no sleeping."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from rhosocial.agentplane.assist.tools import (
    AsyncCalendarTool,
    CalendarError,
    CalendarInput,
    CalendarOperation,
    CalendarTool,
    FixedClock,
    ToolCall,
    ToolState,
)

INSTANT = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)


def _tool() -> CalendarTool:
    return CalendarTool(clock=FixedClock(INSTANT), timezone=timezone.utc)


def _call(**arguments: object) -> ToolCall:
    return ToolCall(call_id="cal-1", name="calendar", arguments=arguments)


def test_now_uses_the_injected_clock() -> None:
    outcome = _tool().execute(_call(operation="now"))
    assert outcome.state is ToolState.COMPLETED
    assert outcome.data["iso"] == "2024-01-01T12:00:00+00:00"
    assert outcome.data["weekday"] == "Monday"


def test_shift_adds_days_and_hours() -> None:
    outcome = _tool().execute(_call(operation="shift", days=1, hours=3))
    assert outcome.data["iso"] == "2024-01-02T15:00:00+00:00"


def test_shift_can_subtract() -> None:
    outcome = _tool().execute(
        _call(operation="shift", at="2024-03-01T00:00:00+00:00", days=-1, hours=-2)
    )
    assert outcome.data["iso"] == "2024-02-28T22:00:00+00:00"


def test_weekday_of_an_explicit_date() -> None:
    outcome = _tool().execute(_call(operation="weekday", at="2024-02-29T00:00:00+00:00"))
    assert outcome.data["weekday"] == "Thursday"


def test_parse_preserves_the_offset() -> None:
    outcome = _tool().execute(_call(operation="parse", at="2024-01-02T03:04:05+08:00"))
    assert outcome.data["iso"] == "2024-01-02T03:04:05+08:00"
    assert outcome.data["offset"] == "+0800"


def test_format_moves_to_the_tool_timezone() -> None:
    outcome = _tool().execute(_call(operation="format", at="2024-01-02T03:04:05+08:00"))
    assert outcome.data["iso"] == "2024-01-01T19:04:05+00:00"


def test_difference_in_days() -> None:
    outcome = _tool().execute(_call(operation="difference", at="2024-01-01", other="2024-01-31"))
    assert outcome.data["days"] == 30
    assert outcome.data["seconds"] == 30 * 86400.0


@pytest.mark.parametrize(
    "arguments",
    [
        {"operation": "difference", "at": "2024-01-01"},
        {"operation": "parse"},
        {"operation": "now", "days": 1},
        {"operation": "nope"},
        {"operation": "shift", "days": 40000},
        {"operation": "parse", "at": "not-a-date"},
    ],
)
def test_invalid_requests_fail_without_raising(arguments: dict) -> None:
    outcome = _tool().execute(_call(**arguments))
    assert outcome.state is ToolState.ERROR
    assert outcome.error


def test_mixed_awareness_fails_without_a_timezone() -> None:
    tool = CalendarTool(clock=FixedClock(INSTANT))
    outcome = tool.execute(
        _call(
            operation="difference",
            at="2024-01-01T00:00:00+00:00",
            other="2024-01-02",
        )
    )
    assert outcome.state is ToolState.ERROR
    assert outcome.error


def test_input_rejects_out_of_range_values() -> None:
    with pytest.raises(CalendarError):
        CalendarInput(operation=CalendarOperation.SHIFT, hours=900000)
    with pytest.raises(CalendarError):
        CalendarInput(operation=CalendarOperation.DIFFERENCE, at="2024-01-01")


def test_tool_requires_a_clock() -> None:
    with pytest.raises(CalendarError):
        CalendarTool(clock=object())  # type: ignore[arg-type]


async def test_async_track_matches_the_sync_tool() -> None:
    tool = AsyncCalendarTool(clock=FixedClock(INSTANT), timezone=timezone.utc)
    outcome = await tool.execute(_call(operation="now"))
    assert outcome.data["iso"] == "2024-01-01T12:00:00+00:00"
    assert tool.spec == CalendarTool.tool_spec()
