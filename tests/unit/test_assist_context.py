# tests/unit/test_assist_context.py
"""Context accounting, trimming order and stable-prefix reproducibility."""

from __future__ import annotations

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    ContextBudget,
    ContextPlan,
    ContextSegment,
    ContextUsage,
    Message,
    Role,
    TextPart,
    TokenCounter,
    ToolOutcome,
    ToolResultPart,
    TurnUsage,
)

from .assist_samples import (
    UnitCounter,
    json_round_trip,
    sample_plan,
    sample_turn_usage,
    sample_usage,
)


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (
            ContextSegment(kind="text", source_id="t-1", tokens=3, stable=True),
            ContextSegment.from_json,
        ),
        (sample_usage(), ContextUsage.from_json),
        (sample_turn_usage(), TurnUsage.from_json),
        (sample_plan(), ContextPlan.from_json),
    ],
)
def test_every_context_member_round_trips(value, decoder) -> None:
    assert json_round_trip(value, decoder) == value


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (
            ContextSegment(kind="text", source_id="t-1", tokens=3, stable=True),
            ContextSegment.from_json,
        ),
        (sample_usage(), ContextUsage.from_json),
        (sample_turn_usage(), TurnUsage.from_json),
        (sample_plan(), ContextPlan.from_json),
    ],
)
def test_every_context_member_rejects_unknown_fields(value, decoder) -> None:
    payload = value.to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        decoder(payload)


def test_usage_derives_its_ratios() -> None:
    usage = sample_usage()
    assert usage.used_tokens == 20
    assert usage.stable_tokens == 10
    assert usage.remaining_tokens == 80
    assert usage.cache_hit_rate == pytest.approx(7 / 20)
    assert usage.utilization == pytest.approx(0.2)


def test_usage_rejects_cached_tokens_beyond_used() -> None:
    with pytest.raises(ValidationError):
        ContextUsage(
            segments=(ContextSegment(kind="text", source_id="x", tokens=1),),
            budget=10,
            cached_tokens=2,
        )


def test_a_segment_rejects_negative_tokens() -> None:
    with pytest.raises(ValidationError):
        ContextSegment(kind="text", source_id="x", tokens=-1)


def test_budget_validates_its_policy() -> None:
    with pytest.raises(ValidationError):
        ContextBudget(max_tokens=0)
    with pytest.raises(ValidationError):
        ContextBudget(max_tokens=10, recent_messages=0)
    with pytest.raises(ValidationError):
        ContextBudget(max_tokens=10, keep_tool_results=-1)


def test_token_counter_is_structural() -> None:
    assert isinstance(UnitCounter(), TokenCounter)
    assert not isinstance(object(), TokenCounter)


def _messages() -> tuple[Message, ...]:
    """Six one-part messages: four stable, two recent, four tool results."""
    return (
        Message(role=Role.USER, parts=(TextPart(id="t0", text="zero"),)),
        Message(
            role=Role.TOOL,
            parts=(ToolResultPart(id="r0", call_id="c0", outcome=ToolOutcome.ok("0")),),
        ),
        Message(
            role=Role.TOOL,
            parts=(ToolResultPart(id="r1", call_id="c1", outcome=ToolOutcome.ok("1")),),
        ),
        Message(
            role=Role.TOOL,
            parts=(ToolResultPart(id="r2", call_id="c2", outcome=ToolOutcome.ok("2")),),
        ),
        Message(
            role=Role.TOOL,
            parts=(ToolResultPart(id="r3", call_id="c3", outcome=ToolOutcome.ok("3")),),
        ),
        Message(role=Role.USER, parts=(TextPart(id="t5", text="newest"),)),
    )


@pytest.mark.parametrize(
    ("max_tokens", "expected_dropped"),
    [
        # Only the excess tool results: the newest two are kept.
        (10, ("r0", "r1")),
        # Then the oldest stable message, before any tail segment.
        (3, ("t0", "r0", "r1")),
        # Then the remaining stable tool result, still before the tail.
        (2, ("t0", "r0", "r1", "r2")),
        # Only then the tail's non-final segment; the newest message stays.
        (1, ("t0", "r0", "r1", "r2", "r3")),
    ],
)
def test_trimming_order_is_tool_results_then_stable_then_tail(
    max_tokens: int, expected_dropped: tuple[str, ...]
) -> None:
    budget = ContextBudget(max_tokens=max_tokens, recent_messages=2, keep_tool_results=2)
    plan = budget.plan(_messages(), counter=UnitCounter())
    assert tuple(segment.source_id for segment in plan.dropped) == expected_dropped


def test_the_newest_message_is_never_dropped() -> None:
    budget = ContextBudget(max_tokens=1, recent_messages=2, keep_tool_results=0)
    plan = budget.plan(_messages(), counter=UnitCounter())
    assert plan.tail[-1].source_id == "t5"


def test_the_summary_is_never_dropped() -> None:
    budget = ContextBudget(max_tokens=1, recent_messages=1, keep_tool_results=0)
    plan = budget.plan(_messages(), summary="prior", counter=UnitCounter())
    assert any(segment.kind == "summary" for segment in plan.stable)


def test_stable_segments_are_grouped_first_and_reproducible() -> None:
    budget = ContextBudget(max_tokens=1000, recent_messages=2, keep_tool_results=2)
    first = budget.plan(_messages(), summary="prior", counter=UnitCounter())
    second = budget.plan(_messages(), summary="prior", counter=UnitCounter())
    assert first == second
    assert first.stable_prefix_json() == second.stable_prefix_json()
    assert all(segment.stable for segment in first.stable)
    assert not any(segment.stable for segment in first.tail)
    assert [segment.source_id for segment in first.stable] == [
        "summary",
        "t0",
        "r2",
    ]
    assert [segment.source_id for segment in first.tail] == ["r3", "t5"]


def test_changing_only_the_tail_keeps_the_stable_prefix() -> None:
    budget = ContextBudget(max_tokens=1000, recent_messages=2, keep_tool_results=2)
    base = budget.plan(_messages(), summary="prior", counter=UnitCounter())
    changed = _messages()[:-1] + (
        Message(role=Role.USER, parts=(TextPart(id="t5", text="different"),)),
    )
    other = budget.plan(changed, summary="prior", counter=UnitCounter())
    assert base.stable_prefix_json() == other.stable_prefix_json()


def test_a_plan_reports_when_the_newest_message_cannot_fit() -> None:
    message = Message(
        role=Role.USER,
        parts=(TextPart(id="a", text="a"), TextPart(id="b", text="b")),
    )
    budget = ContextBudget(max_tokens=1, recent_messages=1, keep_tool_results=0)
    plan = budget.plan((message,), counter=UnitCounter())
    assert plan.fits is False
    assert [segment.source_id for segment in plan.tail] == ["a", "b"]


def test_the_planner_rejects_a_foreign_message() -> None:
    budget = ContextBudget(max_tokens=10)
    with pytest.raises(ValidationError):
        budget.plan(("not a message",), counter=UnitCounter())  # type: ignore[arg-type]


def test_the_planner_requires_a_token_counter() -> None:
    budget = ContextBudget(max_tokens=10)
    with pytest.raises(ValidationError):
        budget.plan((), counter=object())  # type: ignore[arg-type]
