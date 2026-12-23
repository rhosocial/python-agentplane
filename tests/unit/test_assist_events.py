# tests/unit/test_assist_events.py
"""Event union round-trips and the part-driven fold."""

from __future__ import annotations

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    AssistantEvent,
    AssistantReply,
    ContextSegment,
    ContextUsage,
    ContextUsageReported,
    ErrorRaised,
    EventKind,
    PartCreated,
    PartFinished,
    PartUpdated,
    ReasoningPart,
    SessionCompacted,
    StepFinished,
    StepStarted,
    SuggestionCreated,
    SummaryPart,
    TextPart,
    ToolCall,
    ToolCallPart,
    ToolOutcome,
    ToolResultPart,
    ToolState,
    ToolStateChanged,
)

from .assist_samples import SUGGESTION_ID, json_round_trip, sample_events, sample_usage


@pytest.mark.parametrize("kind", list(EventKind))
def test_every_event_member_round_trips(kind: EventKind) -> None:
    event = sample_events()[kind]
    assert json_round_trip(event, AssistantEvent.from_json) == event


@pytest.mark.parametrize("kind", list(EventKind))
def test_every_event_member_rejects_unknown_fields(kind: EventKind) -> None:
    payload = sample_events()[kind].to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        AssistantEvent.from_json(payload)


def test_event_kind_values_are_pinned() -> None:
    assert [kind.value for kind in EventKind] == [
        "part.created",
        "part.updated",
        "part.finished",
        "tool.state",
        "step.started",
        "step.finished",
        "suggestion.created",
        "error",
        "session.compacted",
        "context.usage",
    ]


def test_fold_applies_events_in_order() -> None:
    call = ToolCallPart(
        id="call-part-1",
        call=ToolCall(call_id="call-1", name="outline"),
        state=ToolState.PENDING,
    )
    events = (
        PartCreated(part=TextPart(id="text-1", text="Hello")),
        PartCreated(part=call),
        PartUpdated(part=TextPart(id="text-1", text="Hello world")),
        PartFinished(part_id="text-1"),
        ToolStateChanged(call_id="call-1", state=ToolState.RUNNING),
        ToolStateChanged(call_id="call-1", state=ToolState.COMPLETED),
        PartCreated(
            part=ToolResultPart(id="result-1", call_id="call-1", outcome=ToolOutcome.ok("done"))
        ),
        StepStarted(index=0),
        StepFinished(index=0),
        SuggestionCreated(suggestion_id=SUGGESTION_ID),
        ErrorRaised(message="warning"),
    )
    reply = AssistantReply.fold(events)
    assert [part.id for part in reply.parts] == [
        "text-1",
        "call-part-1",
        "result-1",
        "step-0",
    ]
    assert reply.text == "Hello world"
    assert reply.tools[0].state is ToolState.COMPLETED
    assert reply.part("text-1").finished is True  # type: ignore[union-attr]
    assert reply.part("step-0").finished is True  # type: ignore[union-attr]
    assert reply.suggestions == (SUGGESTION_ID,)
    assert reply.errors == ("warning",)


def test_text_is_only_the_text_parts() -> None:
    reply = AssistantReply.fold(
        (
            PartCreated(part=ReasoningPart(id="r", text="private reasoning")),
            PartCreated(part=SummaryPart(id="s", text="old summary")),
            PartCreated(
                part=ToolResultPart(
                    id="tr", call_id="c", outcome=ToolOutcome.ok("long tool output")
                )
            ),
            PartCreated(part=TextPart(id="t", text="answer")),
        )
    )
    assert reply.text == "answer"


def test_fold_records_the_latest_context_usage() -> None:
    usage = sample_usage()
    reply = AssistantReply.fold((ContextUsageReported(usage=usage),))
    assert reply.usage == usage


def test_fold_rejects_an_illegal_tool_transition() -> None:
    reply = AssistantReply.fold(
        (
            PartCreated(
                part=ToolCallPart(
                    id="p",
                    call=ToolCall(call_id="c", name="outline"),
                    state=ToolState.COMPLETED,
                )
            ),
        )
    )
    with pytest.raises(ValidationError):
        reply.apply(ToolStateChanged(call_id="c", state=ToolState.RUNNING))


@pytest.mark.parametrize(
    "events",
    [
        (
            PartCreated(part=TextPart(id="x", text="a")),
            PartCreated(part=TextPart(id="x", text="b")),
        ),
        (PartUpdated(part=TextPart(id="missing", text="a")),),
        (PartFinished(part_id="missing"),),
        (ToolStateChanged(call_id="missing", state=ToolState.RUNNING),),
        (StepFinished(index=3),),
        (StepStarted(index=0), StepStarted(index=0)),
    ],
)
def test_fold_rejects_an_inconsistent_stream(events) -> None:
    with pytest.raises(ValidationError):
        AssistantReply.fold(events)


def test_fold_can_continue_from_an_existing_reply() -> None:
    first = AssistantReply.fold((PartCreated(part=TextPart(id="a", text="x")),))
    second = AssistantReply.fold((PartCreated(part=TextPart(id="b", text="y")),), initial=first)
    assert [part.id for part in second.parts] == ["a", "b"]


def test_reply_round_trips() -> None:
    reply = AssistantReply.fold(
        (
            PartCreated(part=TextPart(id="t", text="answer")),
            SuggestionCreated(suggestion_id=SUGGESTION_ID),
            ErrorRaised(message="warning"),
            ContextUsageReported(usage=sample_usage()),
        )
    )
    assert json_round_trip(reply, AssistantReply.from_json) == reply


def test_reply_rejects_unknown_fields() -> None:
    payload = AssistantReply().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        AssistantReply.from_json(payload)


def test_reply_rejects_duplicate_part_ids() -> None:
    with pytest.raises(ValidationError):
        AssistantReply(parts=(TextPart(id="x"), TextPart(id="x")))


def test_session_compaction_creates_the_summary_part() -> None:
    reply = AssistantReply.fold((SessionCompacted(summary_part_id="summary-1", summary="Earlier"),))
    assert reply.part("summary-1") == SummaryPart(id="summary-1", text="Earlier", finished=True)


def test_context_usage_event_round_trips_with_segments() -> None:
    usage = ContextUsage(
        segments=(ContextSegment(kind="text", source_id="t", tokens=3, stable=True),),
        budget=10,
        cached_tokens=3,
    )
    event = ContextUsageReported(usage=usage)
    assert json_round_trip(event, AssistantEvent.from_json) == event
