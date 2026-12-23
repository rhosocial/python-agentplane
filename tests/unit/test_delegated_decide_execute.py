# tests/unit/test_delegated_decide_execute.py
"""Approval and execution are separate, single-winner, audited transitions."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.errors import StateConflict
from rhosocial.agentplane.security.delegated.base import (
    DECISION_APPROVE,
    DECISION_DENY,
    EVENT_COMPLETED,
    EVENT_CREATED,
    EVENT_DECIDED,
    EVENT_EXECUTED,
    RESULT_PAYLOAD,
    STATE_APPROVED,
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_DENIED,
    STATE_EXPIRED,
    UsageEntry,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.security.delegated.store.sync import (
    InMemoryDelegatedLinkStore,
)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _usage(**overrides) -> UsageEntry:
    values = {
        "purpose": "rotate-token",
        "ttl_seconds": 300,
        "grant_ttl_seconds": 60,
        "result_mode": RESULT_PAYLOAD,
        "result_ttl_seconds": 30,
        "max_executions": 1,
        # These tests exercise the decision/execution mechanics, not binding.
        "subject_binding": False,
    }
    values.update(overrides)
    return UsageEntry(**values)


def _store(clock: Clock, **overrides) -> InMemoryDelegatedLinkStore:
    return InMemoryDelegatedLinkStore(usages=(_usage(**overrides),), clock=clock)


def test_approval_opens_a_grant_window_and_settles_the_link() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", requester="agent-1", name="alice")

    outcome = store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")

    assert outcome is not None
    assert outcome.state == STATE_APPROVED
    assert outcome.grant_expires_at == NOW + timedelta(seconds=60)
    status = store.status(link.uuid)
    assert status is not None
    assert status.state == STATE_APPROVED


def test_a_link_is_decided_once() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")

    with pytest.raises(StateConflict):
        store.decide(link.uuid, decision=DECISION_DENY, subject="alice")


def test_a_denied_link_cannot_execute() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")
    store.decide(link.uuid, decision=DECISION_DENY, subject="alice")

    assert store.status(link.uuid).state == STATE_DENIED
    with pytest.raises(StateConflict):
        store.execute(link.uuid, subject="alice")


def test_execution_needs_an_approval() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")

    with pytest.raises(StateConflict):
        store.execute(link.uuid, subject="alice")


def test_one_approval_executes_once_by_default() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")

    first = store.execute(link.uuid, subject="alice")
    assert first is not None and first.executions == 1

    with pytest.raises(StateConflict):
        store.execute(link.uuid, subject="alice")


def test_the_grant_window_limits_execution() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")

    clock.advance(61)

    assert store.execute(link.uuid, subject="alice") is None
    assert store.status(link.uuid).state == STATE_EXPIRED


def test_execution_parameters_must_equal_the_approval() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")

    with pytest.raises(StateConflict):
        store.execute(link.uuid, subject="alice", params={"name": "bob"})


def test_finishing_completes_and_holds_the_payload_for_one_read() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", requester="agent-1", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    store.execute(link.uuid, subject="alice")

    status = store.finish(link.uuid, ok=True, result={"repos": ["acme/demo"]})

    assert status is not None
    assert status.state == STATE_COMPLETED
    assert status.result_available is True
    assert status.result == {"repos": ["acme/demo"]}
    assert store.view_result(link.uuid, subject="alice") == {"repos": ["acme/demo"]}
    assert store.view_result(link.uuid, subject="alice") is None


def test_a_non_requester_never_sees_the_result() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", requester="agent-1", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    store.execute(link.uuid, subject="alice")
    store.finish(link.uuid, ok=True, result={"secret": "x"})

    status = store.status(link.uuid, requester="agent-2")

    assert status.result_available is False
    assert status.result is None


def test_the_result_expires() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", requester="agent-1", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    store.execute(link.uuid, subject="alice")
    store.finish(link.uuid, ok=True, result={"secret": "x"})

    clock.advance(31)

    status = store.status(link.uuid, requester="agent-1")
    assert status.result_available is False
    assert store.view_result(link.uuid, subject="alice") is None


def test_cancelling_is_terminal() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", name="alice")

    cancelled = store.cancel(link.uuid, subject="alice", reason="not needed")

    assert cancelled is not None
    assert cancelled.state == STATE_CANCELLED
    with pytest.raises(StateConflict):
        store.cancel(link.uuid, subject="alice")


def test_the_event_trail_records_each_winning_transition() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="rotate-token", requester="agent-1", name="alice")
    store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    store.execute(link.uuid, subject="alice")
    store.finish(link.uuid, ok=True, result={"ok": True})

    events = [event.event for event in store.events(link.uuid)]

    assert events == [EVENT_CREATED, EVENT_DECIDED, EVENT_EXECUTED, EVENT_COMPLETED]


def test_an_unknown_token_answers_none_everywhere() -> None:
    clock = Clock()
    store = _store(clock)

    assert store.decide("nope", decision=DECISION_APPROVE) is None
    assert store.execute("nope") is None
    assert store.finish("nope", ok=True) is None
    assert store.status("nope") is None
    assert store.events("nope") == ()


async def test_the_async_store_has_the_same_transitions() -> None:
    clock = Clock()
    store = AsyncInMemoryDelegatedLinkStore(usages=(_usage(),), clock=clock)
    link = await store.issue(purpose="rotate-token", requester="agent-1", name="alice")

    approved = await store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    assert approved is not None and approved.state == STATE_APPROVED

    executed = await store.execute(link.uuid, subject="alice")
    assert executed is not None and executed.executions == 1

    status = await store.finish(link.uuid, ok=True, result={"ok": True})
    assert status is not None and status.state == STATE_COMPLETED
    assert await store.view_result(link.uuid, subject="alice") == {"ok": True}
    assert [event.event for event in await store.events(link.uuid)] == [
        EVENT_CREATED,
        EVENT_DECIDED,
        EVENT_EXECUTED,
        EVENT_COMPLETED,
    ]


async def test_the_status_tool_reports_the_bounded_view() -> None:
    from rhosocial.agentplane.security.delegated.actions.async_ import AsyncLinkStatusView
    from rhosocial.agentplane.security.delegated.base import DelegatedStateInput

    clock = Clock()
    store = AsyncInMemoryDelegatedLinkStore(usages=(_usage(),), clock=clock)
    link = await store.issue(purpose="rotate-token", requester="agent-1", name="alice")
    action = AsyncLinkStatusView(store)

    unknown = await action.run(ActionContext(input=DelegatedStateInput("nope")))
    assert unknown == {"token": "nope", "state": "unknown"}

    await store.decide(link.uuid, decision=DECISION_APPROVE, subject="alice")
    result = await action.run(
        ActionContext(
            input=DelegatedStateInput(link.uuid),
            transport={"requester": "agent-1"},
        )
    )

    assert result["state"] == "approved"
    assert result["decision"] == "approve"
    assert result["executions"] == 0
    assert result["grant_expires_at"] == (NOW + timedelta(seconds=60)).isoformat()
    assert result["result_available"] is False
