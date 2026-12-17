# tests/unit/test_delegated_wait.py
"""The delegated MCP tools: bounded wait, public data only, well-formed specs."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from rhosocial.agentplane import (
    ActionContext,
    DelegatedIssueInput,
    DelegatedStateInput,
    DelegatedWaitInput,
    UsageEntry,
    ValidationError,
)
from rhosocial.agentplane.guard import assert_typed_action_io
from rhosocial.agentplane.security.delegated.actions.async_ import (
    AsyncWaitForDelegatedLink,
    async_delegated_mcp_specs,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)

USAGE = UsageEntry(
    purpose="update_card", ttl_seconds=60, target="card.update", subject_binding=False
)


class FakeClock:
    """Deterministic event-loop clock: sleeping advances time."""

    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def time(self) -> float:
        return self.now

    async def sleep(self, delay: float) -> None:
        self.sleeps.append(delay)
        self.now += delay


def _store() -> AsyncInMemoryDelegatedLinkStore:
    return AsyncInMemoryDelegatedLinkStore(base_url="https://web.example", usages=(USAGE,))


def _action(
    store: AsyncInMemoryDelegatedLinkStore,
    clock: FakeClock,
    *,
    poll_interval: float = 1.0,
) -> AsyncWaitForDelegatedLink:
    return AsyncWaitForDelegatedLink(
        store,
        poll_interval=poll_interval,
        clock=clock.time,
        sleep=clock.sleep,
    )


async def _wait(action: AsyncWaitForDelegatedLink, token: str, timeout: float) -> dict:
    return await action.run(ActionContext(input=DelegatedWaitInput(token, timeout)))


async def test_pending_times_out_within_the_budget() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    clock = FakeClock()

    result = await _wait(_action(store, clock), link.uuid, timeout=5)

    assert result == {"status": "timeout", "data": None}
    assert clock.now == pytest.approx(5)
    assert sum(clock.sleeps) == pytest.approx(5)
    assert max(clock.sleeps) <= 1.0


async def test_timeout_shorter_than_poll_interval_never_oversleeps() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    clock = FakeClock()

    result = await _wait(_action(store, clock, poll_interval=10), link.uuid, timeout=0.25)

    assert result == {"status": "timeout", "data": None}
    assert clock.now == pytest.approx(0.25)
    assert clock.sleeps == [pytest.approx(0.25)]


async def test_zero_timeout_observes_once_and_returns() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    result = await _wait(_action(store, FakeClock()), link.uuid, timeout=0)

    assert result == {"status": "timeout", "data": None}


async def test_a_decision_completes_the_wait_without_sleeping() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    await store.decide(link.uuid, decision="approve")
    clock = FakeClock()

    result = await _wait(_action(store, clock), link.uuid, timeout=5)

    assert result == {"status": "completed", "data": {"uuid": link.uuid}}
    assert clock.sleeps == []


async def test_expired_link_reports_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    from rhosocial.agentplane.security.delegated.store import async_ as store_module

    store = _store()
    link = await store.issue(purpose="update_card")
    later = datetime.now(timezone.utc) + timedelta(seconds=61)
    monkeypatch.setattr(store_module, "_now", lambda: later)

    result = await _wait(_action(store, FakeClock()), link.uuid, timeout=5)

    assert result == {"status": "expired", "data": None}


async def test_unknown_token_is_invalid() -> None:
    result = await _wait(_action(_store(), FakeClock()), "nope", timeout=5)

    assert result == {"status": "invalid", "data": None}


async def test_a_failed_execution_reports_its_reason() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    await store.decide(link.uuid, decision="approve")
    await store.execute(link.uuid)
    await store.finish(
        link.uuid,
        ok=False,
        error_code="forbidden",
        error_message="GitHub rejected the new token",
    )

    result = await _wait(_action(store, FakeClock()), link.uuid, timeout=5)

    assert result == {
        "status": "failed",
        "data": None,
        "error_code": "forbidden",
        "error_message": "GitHub rejected the new token",
    }


async def test_status_reports_the_failure_reason() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    await store.decide(link.uuid, decision="approve")
    await store.execute(link.uuid)
    await store.finish(
        link.uuid,
        ok=False,
        error_code="forbidden",
        error_message="GitHub rejected the new token",
    )

    _, _, _, status_spec = async_delegated_mcp_specs(store)
    result = await status_spec.action.run(ActionContext(input=DelegatedStateInput(link.uuid)))

    assert result["state"] == "failed"
    assert result["error_code"] == "forbidden"
    assert result["error_message"] == "GitHub rejected the new token"


async def test_wait_never_returns_private_link_fields() -> None:
    store = _store()
    link = await store.issue(purpose="update_card", card="4111")
    await store.decide(link.uuid, decision="approve")

    result = await _wait(_action(store, FakeClock()), link.uuid, timeout=5)

    assert result["status"] == "completed"
    assert "4111" not in str(result)
    assert "card" not in str(result)


async def test_request_action_returns_only_public_link_facts() -> None:
    store = _store()
    request, _, _, _ = async_delegated_mcp_specs(store)
    raw = {"purpose": "update_card", "card": "4111"}

    result = await request.action.run(
        ActionContext(input=DelegatedIssueInput.from_protocol_data(raw))
    )

    assert set(result) == {
        "uuid",
        "url",
        "display_origin",
        "purpose_label",
        "expires_at",
    }
    assert result["display_origin"] == "https://web.example"
    assert "4111" not in str(result)


def test_mcp_specs_are_well_formed() -> None:
    specs = async_delegated_mcp_specs(_store())

    assert [spec.id for spec in specs] == [
        "delegated.request",
        "delegated.wait",
        "delegated.purposes",
        "delegated.status",
    ]
    for spec in specs:
        assert spec.track == "async"
        assert spec.scopes == frozenset()
        assert spec.surfaces == frozenset({"mcp"})
        assert spec.mcp is not None
        assert spec.input is not None
    assert specs[0].effect == "write"
    assert specs[0].is_idempotent is False
    assert specs[1].effect == "read"
    assert specs[1].is_idempotent is True
    assert_typed_action_io(specs)


def test_wait_input_rejects_a_negative_timeout() -> None:
    with pytest.raises(ValidationError):
        DelegatedWaitInput.from_protocol_data({"token": "x", "timeout": -1})


def test_wait_input_rejects_a_non_numeric_timeout() -> None:
    with pytest.raises(ValidationError):
        DelegatedWaitInput.from_protocol_data({"token": "x", "timeout": "soon"})


def test_wait_input_defaults_the_timeout() -> None:
    parsed = DelegatedWaitInput.from_protocol_data({"token": "x"})
    assert parsed.timeout == 300


class _RecordingElicitation:
    supports_url = True
    session = "conversation-1"

    def __init__(self) -> None:
        self.completed: list[str] = []

    async def complete(self, elicitation_id: str) -> None:
        self.completed.append(elicitation_id)


async def test_a_terminal_state_completes_the_client_elicitation() -> None:
    """The client that was shown the link hears that the interaction ended."""
    store = _store()
    link = await store.issue(purpose="update_card")
    await store.record_elicitation(link.uuid, session="conversation-1")
    await store.decide(link.uuid, decision="deny")
    elicitation = _RecordingElicitation()

    result = await AsyncWaitForDelegatedLink(store).run(
        ActionContext(
            input=DelegatedWaitInput(link.uuid, 5),
            transport={"elicitation": elicitation},
        )
    )

    assert result == {"status": "declined", "data": None}
    assert elicitation.completed == [link.uuid]
