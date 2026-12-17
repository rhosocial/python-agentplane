# tests/unit/test_delegated_link_modes.py

"""L0: the two link modes and the atomic use claim.

``once`` keeps its redemption semantics. ``session_window`` is authorised by
the authenticated subject on every use, and the store enforces expiry,
revocation, binding and the optional ``max_uses`` budget in one step.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from rhosocial.agentplane import StateConflict, UsageEntry, ValidationError
from rhosocial.agentplane.security.delegated.base import (
    MODE_SESSION_WINDOW,
    USE_COMPLETED,
    USE_EXHAUSTED,
    USE_EXPIRED,
    USE_FAILED,
    USE_NOT_FOUND,
    USE_REVOKED,
    USE_SUBJECT_MISMATCH,
    USE_WRONG_MODE,
    params_digest,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.security.delegated.store.sync import InMemoryDelegatedLinkStore

NOW = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self) -> None:
        self.now = NOW

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: int) -> None:
        self.now += timedelta(seconds=seconds)


def _window(**overrides) -> UsageEntry:
    values = {
        "purpose": "manage_repos",
        "label": "Manage repositories",
        "ttl_seconds": 300,
        "target": "repo.manage",
        "mode": MODE_SESSION_WINDOW,
        "subject_binding": True,
    }
    values.update(overrides)
    return UsageEntry(**values)


def _store(clock: Clock, **overrides) -> InMemoryDelegatedLinkStore:
    return InMemoryDelegatedLinkStore(usages=(_window(**overrides),), clock=clock)


def _async_store(clock: Clock, **overrides) -> AsyncInMemoryDelegatedLinkStore:
    return AsyncInMemoryDelegatedLinkStore(usages=(_window(**overrides),), clock=clock)


# -- UsageEntry ------------------------------------------------------------


def test_a_link_binds_its_subject_by_default() -> None:
    assert UsageEntry(purpose="update_pat").subject_binding is True
    assert UsageEntry(purpose="update_pat").mode == "once"


def test_session_window_must_bind_a_subject() -> None:
    with pytest.raises(ValueError):
        UsageEntry(purpose="x", mode=MODE_SESSION_WINDOW, subject_binding=False)


def test_once_rejects_a_use_budget() -> None:
    with pytest.raises(ValueError):
        UsageEntry(purpose="x", max_uses=3)


def test_session_window_rejects_terminal_result_and_execution_knobs() -> None:
    with pytest.raises(ValueError):
        UsageEntry(purpose="x", mode=MODE_SESSION_WINDOW, result_mode="payload")
    with pytest.raises(ValueError):
        UsageEntry(purpose="x", mode=MODE_SESSION_WINDOW, max_executions=2)
    with pytest.raises(ValueError):
        UsageEntry(purpose="x", mode=MODE_SESSION_WINDOW, grant_ttl_seconds=30)


# -- once ------------------------------------------------------------------


def test_a_once_link_is_not_claimable_by_session() -> None:
    clock = Clock()
    store = InMemoryDelegatedLinkStore(clock=clock)
    store.register_usage(UsageEntry(purpose="rotate", subject_binding=True))
    link = store.issue(purpose="rotate", subject="alice")

    claim = store.claim_use(
        link.uuid, subject="alice", action="rotate", params_digest=params_digest({})
    )

    assert claim.allowed is False
    assert claim.reason == USE_WRONG_MODE


def test_a_window_link_cannot_be_decided_or_executed() -> None:
    clock = Clock()
    store = _store(clock)
    link = store.issue(purpose="manage_repos", subject="alice")

    with pytest.raises(StateConflict):
        store.decide(link.uuid, decision="approve", subject="alice")
    with pytest.raises(StateConflict):
        store.execute(link.uuid, subject="alice")


# -- session_window --------------------------------------------------------


def test_an_unknown_token_is_not_claimable() -> None:
    claim = _store(Clock()).claim_use(
        "nope", subject="alice", action="x", params_digest=params_digest({})
    )
    assert claim.allowed is False
    assert claim.reason == USE_NOT_FOUND


def test_another_subject_cannot_use_the_link() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")

    claim = store.claim_use(link.uuid, subject="bob", action="x", params_digest=params_digest({}))

    assert claim.allowed is False
    assert claim.reason == USE_SUBJECT_MISMATCH


def test_a_window_without_a_budget_is_reusable() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")

    first = store.claim_use(
        link.uuid, subject="alice", action="register", params_digest=params_digest({"a": 1})
    )
    second = store.claim_use(
        link.uuid, subject="alice", action="register", params_digest=params_digest({"a": 2})
    )

    assert first.allowed and first.remaining is None
    assert second.allowed and second.remaining is None
    assert first.use_id != second.use_id


def test_the_budget_is_enforced() -> None:
    store = _store(Clock(), max_uses=2)
    link = store.issue(purpose="manage_repos", subject="alice")

    claims = [
        store.claim_use(
            link.uuid,
            subject="alice",
            action="register",
            params_digest=params_digest({"i": index}),
        )
        for index in range(3)
    ]

    assert [claim.allowed for claim in claims] == [True, True, False]
    assert claims[0].remaining == 1
    assert claims[1].remaining == 0
    assert claims[2].reason == USE_EXHAUSTED


def test_the_window_expires() -> None:
    clock = Clock()
    store = _store(clock, ttl_seconds=10)
    link = store.issue(purpose="manage_repos", subject="alice")

    clock.advance(11)
    claim = store.claim_use(link.uuid, subject="alice", action="x", params_digest=params_digest({}))

    assert claim.allowed is False
    assert claim.reason == USE_EXPIRED


def test_revoking_stops_further_uses() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")

    assert store.revoke(link.uuid) is True
    assert store.revoke(link.uuid) is False
    claim = store.claim_use(link.uuid, subject="alice", action="x", params_digest=params_digest({}))

    assert claim.allowed is False
    assert claim.reason == USE_REVOKED


def test_a_use_records_its_outcome_and_audit_fields() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")
    claim = store.claim_use(
        link.uuid,
        subject="alice",
        action="register",
        params_digest=params_digest({"repo": "a/b"}),
    )
    assert claim.allowed and claim.use_id is not None

    store.record_use(link.uuid, claim.use_id, state=USE_COMPLETED)

    uses = store.uses(link.uuid)
    assert len(uses) == 1
    assert uses[0].state == USE_COMPLETED
    assert uses[0].subject == "alice"
    assert uses[0].action == "register"
    assert uses[0].params_digest == params_digest({"repo": "a/b"})
    assert uses[0].finished_at is not None


def test_a_failed_use_keeps_its_reason() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")
    claim = store.claim_use(
        link.uuid, subject="alice", action="register", params_digest=params_digest({})
    )

    store.record_use(
        link.uuid,
        claim.use_id or 0,
        state=USE_FAILED,
        error_code="forbidden",
        error_message="no",
    )

    use = store.uses(link.uuid)[0]
    assert use.state == USE_FAILED
    assert use.error_code == "forbidden"
    assert use.error_message == "no"


def test_record_use_rejects_a_started_or_unknown_state() -> None:
    store = _store(Clock())
    link = store.issue(purpose="manage_repos", subject="alice")
    claim = store.claim_use(link.uuid, subject="alice", action="x", params_digest=params_digest({}))

    with pytest.raises(ValidationError):
        store.record_use(link.uuid, claim.use_id or 0, state="started")


def test_revoking_a_once_link_blocks_its_decision() -> None:
    store = InMemoryDelegatedLinkStore(clock=Clock())
    store.register_usage(UsageEntry(purpose="rotate", subject_binding=False))
    link = store.issue(purpose="rotate")

    assert store.revoke(link.uuid) is True
    assert store.decide(link.uuid, decision="approve") is None


# -- async twin ------------------------------------------------------------


async def test_the_async_store_matches_the_sync_semantics() -> None:
    clock = Clock()
    store = _async_store(clock, max_uses=1)
    link = await store.issue(purpose="manage_repos", subject="alice")

    first = await store.claim_use(
        link.uuid, subject="alice", action="register", params_digest=params_digest({})
    )
    second = await store.claim_use(
        link.uuid, subject="alice", action="register", params_digest=params_digest({})
    )

    assert first.allowed is True and first.remaining == 0
    assert second.allowed is False and second.reason == USE_EXHAUSTED


async def test_concurrent_claims_never_exceed_the_budget() -> None:
    clock = Clock()
    store = _async_store(clock, max_uses=3)
    link = await store.issue(purpose="manage_repos", subject="alice")

    claims = await asyncio.gather(
        *[
            store.claim_use(
                link.uuid,
                subject="alice",
                action="register",
                params_digest=params_digest({"i": index}),
            )
            for index in range(12)
        ]
    )

    allowed = [claim for claim in claims if claim.allowed]
    refused = [claim for claim in claims if not claim.allowed]
    assert len(allowed) == 3
    assert len(refused) == 9
    assert all(claim.reason == USE_EXHAUSTED for claim in refused)
