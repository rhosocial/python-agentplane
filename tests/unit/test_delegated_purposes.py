# tests/unit/test_delegated_purposes.py
"""The catalogue read: a purpose's reason vocabulary, without a schema change."""

from __future__ import annotations

import pytest

from rhosocial.agentplane.context import ActionContext
from rhosocial.agentplane.errors import NotFound
from rhosocial.agentplane.security.delegated.actions.async_ import (
    AsyncListDelegatedPurposes,
)
from rhosocial.agentplane.security.delegated.actions.sync import ListDelegatedPurposes
from rhosocial.agentplane.security.delegated.base import (
    EXACTLY_ONE,
    ONE_OR_MORE,
    DelegatedPurposesInput,
    ReasonCode,
    ReasonPolicy,
    UsageEntry,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.security.delegated.store.sync import (
    InMemoryDelegatedLinkStore,
)


def _policy() -> ReasonPolicy:
    return ReasonPolicy(
        codes={
            "pat_expired": ReasonCode(
                code="pat_expired",
                labels={"en": "Token expired", "zh_CN": "令牌已过期"},
            ),
            "leaked": ReasonCode(
                code="leaked",
                labels={"en": "Token may have leaked"},
                description="the value may be known to someone else",
                risk="sensitive",
            ),
        },
        cardinality=EXACTLY_ONE,
        version=4,
    )


def _entries() -> tuple[UsageEntry, ...]:
    return (
        UsageEntry(purpose="update_pat", ttl_seconds=300, reasons=_policy()),
        UsageEntry(purpose="open_settings", ttl_seconds=60),
    )


async def test_every_purpose_is_described_in_the_requested_language() -> None:
    store = AsyncInMemoryDelegatedLinkStore(usages=_entries())
    action = AsyncListDelegatedPurposes(store)

    result = await action.run(
        ActionContext(input=DelegatedPurposesInput(locale="zh_CN"))
    )

    by_purpose = {entry["purpose"]: entry for entry in result["purposes"]}
    assert by_purpose["update_pat"]["reason_version"] == 4
    assert by_purpose["update_pat"]["reason_cardinality"] == EXACTLY_ONE
    assert by_purpose["update_pat"]["reasons"][0] == {
        "code": "pat_expired",
        "label": "令牌已过期",
        "risk": "info",
    }
    # A purpose without a vocabulary says so, instead of inventing one.
    assert by_purpose["open_settings"]["reasons"] == []


async def test_one_purpose_can_be_asked_for_by_name() -> None:
    store = AsyncInMemoryDelegatedLinkStore(usages=_entries())
    action = AsyncListDelegatedPurposes(store)

    result = await action.run(
        ActionContext(input=DelegatedPurposesInput(purpose="update_pat"))
    )

    assert [entry["purpose"] for entry in result["purposes"]] == ["update_pat"]
    assert result["purposes"][0]["reasons"][1]["description"]


async def test_an_unknown_purpose_is_not_silently_empty() -> None:
    store = AsyncInMemoryDelegatedLinkStore(usages=_entries())
    action = AsyncListDelegatedPurposes(store)

    with pytest.raises(NotFound):
        await action.run(
            ActionContext(input=DelegatedPurposesInput(purpose="nope"))
        )


def test_the_sync_track_answers_the_same_way() -> None:
    store = InMemoryDelegatedLinkStore(usages=_entries())
    action = ListDelegatedPurposes(store)

    result = action.run(ActionContext(input=DelegatedPurposesInput()))

    assert [entry["purpose"] for entry in result["purposes"]] == [
        "update_pat",
        "open_settings",
    ]
    assert result["purposes"][0]["reason_cardinality"] == EXACTLY_ONE


def test_the_input_accepts_a_purpose_and_locale_only() -> None:
    data = DelegatedPurposesInput.from_protocol_data(
        {"purpose": "update_pat", "locale": "zh_CN"}
    )

    assert data.purpose == "update_pat"
    assert data.locale == "zh_CN"


def test_a_multi_select_policy_reports_its_limit() -> None:
    policy = ReasonPolicy(
        codes={"a": ReasonCode(code="a", labels={"en": "A"})},
        cardinality=ONE_OR_MORE,
        max_selected=2,
        version=1,
    )
    store = InMemoryDelegatedLinkStore(
        usages=(UsageEntry(purpose="multi", reasons=policy),)
    )

    result = ListDelegatedPurposes(store).run(ActionContext(input=DelegatedPurposesInput()))

    assert result["purposes"][0]["reason_max_selected"] == 2
