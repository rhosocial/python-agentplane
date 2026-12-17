# tests/unit/test_delegated_store.py
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from rhosocial.agentplane import UsageEntry
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.security.delegated.store.sync import InMemoryDelegatedLinkStore

USAGE = UsageEntry(
    purpose="update_card", ttl_seconds=60, target="card.update", subject_binding=False
)


def _store() -> InMemoryDelegatedLinkStore:
    store = InMemoryDelegatedLinkStore(base_url="https://web.example")
    store.register_usage(USAGE)
    return store


def test_issue_requires_a_registered_purpose() -> None:
    with pytest.raises(ValueError):
        _store().issue(purpose="unknown")


def test_issue_returns_opaque_link() -> None:
    link = _store().issue(purpose="update_card", subject="alice", card="4111")
    assert link.uuid
    assert link.url == f"https://web.example/auth/delegated/{link.uuid}"
    assert link.expires_at > datetime.now(timezone.utc)


def test_check_then_a_single_decision() -> None:
    store = _store()
    link = store.issue(purpose="update_card", card="4111")

    delegation = store.check(link.uuid)
    assert delegation is not None
    assert delegation.purpose == "update_card"
    assert delegation.fields == {"card": "4111"}
    assert store.state(link.uuid) == "pending"

    outcome = store.decide(link.uuid, decision="approve")
    assert outcome is not None
    assert store.state(link.uuid) == "approved"
    assert store.check(link.uuid) is None


def test_expired_link_is_rejected_everywhere(monkeypatch) -> None:
    from rhosocial.agentplane.security.delegated.store import sync as store_module

    store = _store()
    link = store.issue(purpose="update_card")
    later = datetime.now(timezone.utc) + timedelta(seconds=61)
    monkeypatch.setattr(store_module, "_now", lambda: later)

    assert store.check(link.uuid) is None
    assert store.decide(link.uuid, decision="approve") is None
    assert store.state(link.uuid) == "expired"


def test_subject_binding_requires_the_same_subject() -> None:
    store = InMemoryDelegatedLinkStore()
    store.register_usage(
        UsageEntry(purpose="update_card", target="card.update", subject_binding=True)
    )
    link = store.issue(purpose="update_card", subject="alice")

    assert store.check(link.uuid) is None
    assert store.check(link.uuid, subject="bob") is None
    assert store.check(link.uuid, subject="alice") is not None
    assert store.decide(link.uuid, decision="approve", subject="bob") is None
    assert store.decide(link.uuid, decision="approve", subject="alice") is not None


def test_unknown_token_state_is_none() -> None:
    assert _store().state("nope") is None


async def test_async_store_matches_sync_semantics() -> None:
    store = AsyncInMemoryDelegatedLinkStore(base_url="https://web.example")
    await store.register_usage(USAGE)
    link = await store.issue(purpose="update_card", card="4111")

    delegation = await store.check(link.uuid)
    assert delegation is not None
    assert delegation.fields == {"card": "4111"}

    assert await store.decide(link.uuid, decision="approve") is not None
    assert await store.state(link.uuid) == "approved"
