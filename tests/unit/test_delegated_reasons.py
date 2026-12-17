# tests/unit/test_delegated_reasons.py
"""Reasons come from a closed, service-owned vocabulary -- never free text."""

from __future__ import annotations

import pytest

from rhosocial.agentplane import UsageEntry
from rhosocial.agentplane.errors import ValidationError
from rhosocial.agentplane.security.delegated.base import (
    EXACTLY_ONE,
    ONE_OR_MORE,
    REASON_CARDINALITY,
    REASON_DUPLICATE,
    REASON_REQUIRED,
    REASON_UNKNOWN,
    DelegatedIssueInput,
    ReasonCode,
    ReasonPolicy,
)
from rhosocial.agentplane.security.delegated.store.sync import (
    InMemoryDelegatedLinkStore,
)

CATALOGUE = ReasonPolicy(
    codes={
        "pat_expired": ReasonCode(
            code="pat_expired",
            labels={"en": "The stored token expired", "zh_CN": "存储的令牌已过期"},
        ),
        "pat_compromised": ReasonCode(
            code="pat_compromised",
            labels={"en": "The token may be compromised"},
            risk="sensitive",
        ),
    },
    cardinality=EXACTLY_ONE,
    version=3,
)

MULTI = ReasonPolicy(
    codes={
        "repository_not_registered": ReasonCode(
            code="repository_not_registered",
            labels={"en": "This repository is not registered"},
        ),
        "access_change": ReasonCode(code="access_change", labels={"en": "Access needs to change"}),
    },
    cardinality=ONE_OR_MORE,
    max_selected=1,
    version=1,
)


def _code(error: ValidationError) -> str:
    return str(error.details.get("code", ""))


def test_no_reason_is_rejected() -> None:
    with pytest.raises(ValidationError) as caught:
        CATALOGUE.select([])
    assert _code(caught.value) == REASON_REQUIRED


def test_an_unknown_reason_lists_what_is_allowed() -> None:
    with pytest.raises(ValidationError) as caught:
        CATALOGUE.select(["because"])
    assert _code(caught.value) == REASON_UNKNOWN
    assert caught.value.details["unknown"] == ["because"]
    assert set(caught.value.details["allowed"]) == {"pat_expired", "pat_compromised"}


def test_a_repeated_reason_is_rejected() -> None:
    with pytest.raises(ValidationError) as caught:
        MULTI.select(["access_change", "access_change"])
    assert _code(caught.value) == REASON_DUPLICATE


def test_exactly_one_refuses_two() -> None:
    with pytest.raises(ValidationError) as caught:
        CATALOGUE.select(["pat_expired", "pat_compromised"])
    assert _code(caught.value) == REASON_CARDINALITY


def test_one_or_more_respects_max_selected() -> None:
    with pytest.raises(ValidationError) as caught:
        MULTI.select(["repository_not_registered", "access_change"])
    assert _code(caught.value) == REASON_CARDINALITY


def test_a_valid_selection_keeps_its_order() -> None:
    selected = CATALOGUE.select(["pat_compromised"])
    assert [reason.code for reason in selected] == ["pat_compromised"]
    assert selected[0].risk == "sensitive"


def test_an_issued_link_carries_the_label_snapshot() -> None:
    store = InMemoryDelegatedLinkStore(base_url="https://web.example")
    store.register_usage(UsageEntry(purpose="update_pat", reasons=CATALOGUE, subject_binding=False))

    link = store.issue(purpose="update_pat", reason_codes=["pat_expired"])
    delegation = store.check(link.uuid)

    assert delegation is not None
    assert delegation.reasons is not None
    assert delegation.reasons.codes == ("pat_expired",)
    assert delegation.reasons.version == 3
    assert delegation.reasons.labels["pat_expired"] == {
        "en": "The stored token expired",
        "zh_CN": "存储的令牌已过期",
    }
    assert delegation.reasons.label("zh_CN") == (("pat_expired", "存储的令牌已过期"),)
    # No translation for this locale: fall back to English, then the code.
    assert delegation.reasons.label("fr") == (("pat_expired", "The stored token expired"),)


def test_a_purpose_without_a_vocabulary_accepts_no_reason() -> None:
    store = InMemoryDelegatedLinkStore()
    store.register_usage(UsageEntry(purpose="open_settings", subject_binding=False))

    assert store.issue(purpose="open_settings").uuid

    with pytest.raises(ValidationError) as caught:
        store.issue(purpose="open_settings", reason_codes=["because"])
    assert _code(caught.value) == REASON_UNKNOWN


def test_the_issue_input_separates_reasons_from_fields() -> None:
    data = DelegatedIssueInput.from_protocol_data(
        {
            "purpose": "manage_repos",
            "repository": "owner/name",
            "reason_codes": ["repository_not_registered"],
        }
    )

    assert data.fields == {"repository": "owner/name"}
    assert data.reason_codes == ("repository_not_registered",)


def test_the_issue_input_refuses_a_bare_string_or_empty_codes() -> None:
    for raw in ("because", [""], [1]):
        with pytest.raises(ValidationError):
            DelegatedIssueInput.from_protocol_data({"purpose": "manage_repos", "reason_codes": raw})


async def test_the_async_store_snapshots_the_same_way() -> None:
    from rhosocial.agentplane.security.delegated.store.async_ import (
        AsyncInMemoryDelegatedLinkStore,
    )

    store = AsyncInMemoryDelegatedLinkStore()
    await store.register_usage(
        UsageEntry(purpose="update_pat", reasons=MULTI, subject_binding=False)
    )
    link = await store.issue(purpose="update_pat", reason_codes=["access_change"])

    delegation = await store.check(link.uuid)
    assert delegation is not None
    assert delegation.reasons is not None
    assert delegation.reasons.label("en") == (("access_change", "Access needs to change"),)
