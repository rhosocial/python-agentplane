# tests/unit/assist_samples.py
"""Shared values for the assist contract tests.

Every union member has exactly one sample, so the round-trip and
unknown-field tests can be parametrised over the enum instead of repeating
constructors in six files.
"""

from __future__ import annotations

import json
from uuid import UUID

from rhosocial.agentplane.assist import (
    AssistantEvent,
    ChangeCard,
    ChangePart,
    CommandSpec,
    CompletionRequest,
    CompletionResult,
    ContextPlan,
    ContextSegment,
    ContextUsage,
    ContextUsageReported,
    ErrorRaised,
    EventKind,
    FileRefPart,
    Message,
    MessagePart,
    PartCreated,
    PartFinished,
    PartKind,
    PartUpdated,
    ReasoningPart,
    Role,
    Session,
    SessionCompacted,
    StepFinished,
    StepPart,
    StepStarted,
    SuggestionCreated,
    SummaryPart,
    TextPart,
    ToolBudget,
    ToolCall,
    ToolCallDisplay,
    ToolCallPart,
    ToolOutcome,
    ToolResultPart,
    ToolSpec,
    ToolState,
    ToolStateChanged,
    TurnUsage,
    UIChoicePart,
    UIConfirmPart,
    UIDiffPart,
    UIErrorPart,
    UIField,
    UIFormPart,
    UIMarkdownPart,
    UIMediaPart,
    UIOption,
    UITablePart,
    UITextPart,
    UsageReport,
)

SUGGESTION_ID = UUID("12345678-1234-5678-1234-567812345678")
SESSION_ID = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
DOCUMENT_ID = UUID("11111111-2222-3333-4444-555555555555")


class UnitCounter:
    """One token per counted string, so trimming scenarios stay arithmetic."""

    def count(self, text: str) -> int:
        return 1


class CharacterCounter:
    """A deterministic stand-in for a tokenizer (four characters per token)."""

    def count(self, text: str) -> int:
        return max(1, len(text) // 4)


def json_round_trip(value, decoder):
    """Encode through real JSON text and decode with the contract's own parser."""
    return decoder(json.loads(json.dumps(value.to_json())))


def sample_parts() -> dict[PartKind, MessagePart]:
    return {
        PartKind.TEXT: TextPart(id="text-1", text="hello"),
        PartKind.REASONING: ReasoningPart(id="reasoning-1", text="thinking"),
        PartKind.TOOL_CALL: ToolCallPart(
            id="call-part-1",
            call=ToolCall(
                call_id="call-1",
                name="outline",
                arguments={"document": "d-1", "limit": 3},
            ),
            state=ToolState.RUNNING,
            display=ToolCallDisplay.for_call(
                "outline", "document=d-1 limit=3", state=ToolState.RUNNING
            ),
        ),
        PartKind.TOOL_RESULT: ToolResultPart(
            id="result-1",
            call_id="call-1",
            outcome=ToolOutcome.ok("3 blocks", data={"count": 3}),
        ),
        PartKind.FILE_REF: FileRefPart(
            id="file-1", media_id="media-1", media_type="image/png", name="diagram.png"
        ),
        PartKind.CHANGE: ChangePart(
            id="change-1",
            change=ChangeCard(label="2 blocks edited", added=4, removed=1, diff_ref="diff-42"),
            applied=True,
        ),
        PartKind.SUMMARY: SummaryPart(id="summary-1", text="Earlier turns", covers=("text-0",)),
        PartKind.STEP: StepPart(id="step-1", index=0, finished=True),
        PartKind.UI_TEXT: UITextPart(id="ui-text-1", text="Saved", tone="notice"),
        PartKind.UI_MARKDOWN: UIMarkdownPart(id="ui-markdown-1", markdown="**bold**"),
        PartKind.UI_FORM: UIFormPart(
            id="ui-form-1",
            title="Edit the title",
            fields=(
                UIField(name="title", label="Title"),
                UIField(name="body", label="Body", field_type="textarea"),
            ),
            action="article.update",
        ),
        PartKind.UI_CONFIRM: UIConfirmPart(
            id="ui-confirm-1",
            prompt="Apply the suggestion?",
            action="suggestion.decide",
            values={"suggestion_id": "s-1", "accept": True},
        ),
        PartKind.UI_CHOICE: UIChoicePart(
            id="ui-choice-1",
            prompt="Pick a tone",
            options=(
                UIOption(value="formal", label="Formal"),
                UIOption(value="casual", label="Casual"),
            ),
            action="tone.pick",
        ),
        PartKind.UI_DIFF: UIDiffPart(
            id="ui-diff-1", before="The old title", after="The new title", label="Title"
        ),
        PartKind.UI_TABLE: UITablePart(
            id="ui-table-1",
            columns=("name", "runs"),
            rows=(("build", "3"), ("test", "5")),
        ),
        PartKind.UI_MEDIA: UIMediaPart(
            id="ui-media-1", media_id="media-2", alt="Runs chart", caption="Runs per day"
        ),
        PartKind.UI_ERROR: UIErrorPart(
            id="ui-error-1", code="timeout", message="The model timed out", retryable=True
        ),
    }


def sample_messages() -> tuple[Message, ...]:
    parts = sample_parts()
    return (
        Message(
            role=Role.USER,
            parts=(TextPart(id="user-1", text="Outline the article"),),
            seq=0,
        ),
        Message(
            role=Role.ASSISTANT,
            parts=(parts[PartKind.REASONING], parts[PartKind.TOOL_CALL]),
            seq=1,
        ),
        Message(role=Role.TOOL, parts=(parts[PartKind.TOOL_RESULT],), seq=2),
    )


def sample_session() -> Session:
    return Session(id=SESSION_ID, owner="alice", document_id=DOCUMENT_ID, revision=3)


def sample_usage() -> ContextUsage:
    return ContextUsage(
        segments=(
            ContextSegment(kind="summary", source_id="summary", tokens=4, stable=True),
            ContextSegment(kind="text", source_id="text-1", tokens=6, stable=True),
            ContextSegment(kind="tool_result", source_id="result-1", tokens=10),
        ),
        budget=100,
        cached_tokens=7,
    )


def sample_turn_usage() -> TurnUsage:
    return TurnUsage(
        turn=2,
        delta=UsageReport(input_tokens=10, output_tokens=5, cached_tokens=4),
        total=UsageReport(input_tokens=30, output_tokens=12, cached_tokens=9),
    )


def sample_plan() -> ContextPlan:
    return ContextPlan(
        stable=(
            ContextSegment(kind="summary", source_id="summary", tokens=4, stable=True),
            ContextSegment(kind="text", source_id="text-1", tokens=6, stable=True),
        ),
        tail=(ContextSegment(kind="text", source_id="text-2", tokens=8),),
        dropped=(ContextSegment(kind="tool_result", source_id="result-1", tokens=10),),
        max_tokens=20,
    )


def sample_events() -> dict[EventKind, AssistantEvent]:
    return {
        EventKind.PART_CREATED: PartCreated(part=TextPart(id="text-2", text="hi")),
        EventKind.PART_UPDATED: PartUpdated(part=TextPart(id="text-1", text="hello!")),
        EventKind.PART_FINISHED: PartFinished(part_id="text-1"),
        EventKind.TOOL_STATE: ToolStateChanged(
            call_id="call-1",
            state=ToolState.COMPLETED,
            display=ToolCallDisplay.for_call("outline", "done", state=ToolState.COMPLETED),
        ),
        EventKind.STEP_STARTED: StepStarted(index=1),
        EventKind.STEP_FINISHED: StepFinished(index=1),
        EventKind.SUGGESTION_CREATED: SuggestionCreated(suggestion_id=SUGGESTION_ID),
        EventKind.ERROR: ErrorRaised(message="model timeout", code="timeout"),
        EventKind.SESSION_COMPACTED: SessionCompacted(
            summary_part_id="summary-2", summary="Compressed"
        ),
        EventKind.CONTEXT_USAGE: ContextUsageReported(usage=sample_usage()),
    }


def sample_tool_spec() -> ToolSpec:
    return ToolSpec(
        name="outline",
        description="Outline an article",
        schema={"type": "object", "properties": {"document": {"type": "string"}}},
        required_scope="cms.articles:read",
    )


def sample_tool_budget() -> ToolBudget:
    return ToolBudget(calls=4, seconds=30.0, result_chars=64)


def sample_command_spec() -> CommandSpec:
    return CommandSpec(
        id="outline",
        label_key="command.outline",
        required_scope="cms.articles:read",
        prompt_template="Outline the article in {context}. The reader asked: {input}",
        tools=frozenset({"outline", "read_blocks"}),
        output_schema={"type": "object", "properties": {"blocks": {"type": "array"}}},
        max_context_chars=4000,
    )


def sample_completion_request() -> CompletionRequest:
    return CompletionRequest(
        messages=sample_messages(),
        tools=(sample_tool_spec(),),
        temperature=0.2,
        max_tokens=100,
        stop=("END",),
        metadata={"trace_id": "t-1"},
    )


def sample_completion_result() -> CompletionResult:
    return CompletionResult(
        message=Message(
            role=Role.ASSISTANT,
            parts=(TextPart(id="answer-1", text="Here is the outline"),),
            seq=3,
        ),
        usage=UsageReport(input_tokens=10, output_tokens=5, cached_tokens=4),
        finish_reason="stop",
        model="llm-center/example",
    )
