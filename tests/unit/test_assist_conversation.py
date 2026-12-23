# tests/unit/test_assist_conversation.py
"""Conversation contracts: parts, messages and sessions."""

from __future__ import annotations

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    ChangePart,
    Message,
    MessagePart,
    PartKind,
    Role,
    Session,
    TextPart,
    ToolCallPart,
    ToolResultPart,
)

from .assist_samples import (
    SESSION_ID,
    json_round_trip,
    sample_messages,
    sample_parts,
    sample_session,
)


@pytest.mark.parametrize("kind", list(PartKind))
def test_every_part_member_round_trips(kind: PartKind) -> None:
    part = sample_parts()[kind]
    assert json_round_trip(part, MessagePart.from_json) == part


@pytest.mark.parametrize("kind", list(PartKind))
def test_every_part_member_rejects_unknown_fields(kind: PartKind) -> None:
    payload = sample_parts()[kind].to_json()
    payload["unexpected"] = "no"
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)


@pytest.mark.parametrize("kind", list(PartKind))
def test_every_part_member_rejects_a_missing_field(kind: PartKind) -> None:
    payload = sample_parts()[kind].to_json()
    del payload["id"]
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)


def test_part_kind_values_are_pinned() -> None:
    assert [kind.value for kind in PartKind] == [
        "text",
        "reasoning",
        "tool_call",
        "tool_result",
        "file_ref",
        "change",
        "summary",
        "step",
        "ui_text",
        "ui_markdown",
        "ui_form",
        "ui_confirm",
        "ui_choice",
        "ui_diff",
        "ui_table",
        "ui_media",
        "ui_error",
    ]


def test_role_values_are_pinned() -> None:
    assert [role.value for role in Role] == ["user", "assistant", "tool", "summary"]


def test_a_part_json_carries_the_schema_version() -> None:
    assert sample_parts()[PartKind.TEXT].to_json()["schema_version"] == 1


def test_a_part_needs_an_id() -> None:
    with pytest.raises(ValidationError):
        TextPart(id="", text="x")


def test_parts_validate_their_nested_values() -> None:
    with pytest.raises(ValidationError):
        TextPart(id="p", text=1)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ToolCallPart(id="p", call={"call_id": "c", "name": "t"})  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ToolResultPart(id="p", call_id="c", outcome="done")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        ChangePart(id="p", change={"label": "x"})  # type: ignore[arg-type]


def test_message_round_trips() -> None:
    message = sample_messages()[1]
    assert json_round_trip(message, Message.from_json) == message


def test_message_rejects_unknown_fields() -> None:
    payload = sample_messages()[0].to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        Message.from_json(payload)


def test_message_rejects_duplicate_part_ids() -> None:
    with pytest.raises(ValidationError):
        Message(role=Role.USER, parts=(TextPart(id="x"), TextPart(id="x")))


def test_message_rejects_a_foreign_part() -> None:
    with pytest.raises(ValidationError):
        Message(role=Role.USER, parts=({"kind": "text"},))  # type: ignore[arg-type]


def test_message_rejects_an_unknown_role() -> None:
    with pytest.raises(ValidationError):
        Message(role="user")  # type: ignore[arg-type]


def test_message_finds_a_part_by_id() -> None:
    message = sample_messages()[1]
    assert message.part("reasoning-1") is not None
    assert message.part("missing") is None


def test_session_round_trips() -> None:
    session = sample_session()
    assert json_round_trip(session, Session.from_json) == session


def test_session_rejects_unknown_fields() -> None:
    payload = sample_session().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        Session.from_json(payload)


def test_session_validates_its_fields() -> None:
    with pytest.raises(ValidationError):
        Session(id=SESSION_ID, owner="")
    with pytest.raises(ValidationError):
        Session(id=SESSION_ID, owner="alice", revision=-1)
    with pytest.raises(ValidationError):
        Session(id="not-a-uuid", owner="alice")  # type: ignore[arg-type]
