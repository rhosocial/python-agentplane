# tests/unit/test_delegated_states.py
"""The state vocabulary and the pure rules that read it.

Every expiry question is answered by a function over (state, clocks), so the
whole matrix is asserted without a store, a sleep or a database.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from rhosocial.agentplane.security.delegated.base import (
    DECIDABLE,
    STATE_APPROVED,
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_DENIED,
    STATE_EXECUTED,
    STATE_EXPIRED,
    STATE_FAILED,
    STATE_PENDING,
    STATES,
    TERMINAL,
    can_decide,
    can_execute,
    derive_state,
)

NOW = datetime(2026, 12, 16, 12, 0, tzinfo=timezone.utc)
PAST = NOW - timedelta(seconds=1)
FUTURE = NOW + timedelta(seconds=1)


def test_pending_expires_with_its_link_window() -> None:
    assert derive_state(STATE_PENDING, now=NOW, link_expires_at=FUTURE) == STATE_PENDING
    assert derive_state(STATE_PENDING, now=NOW, link_expires_at=PAST) == STATE_EXPIRED
    assert derive_state(STATE_PENDING, now=NOW, link_expires_at=NOW) == STATE_EXPIRED


def test_approval_expires_with_its_grant_window_not_the_link_window() -> None:
    assert (
        derive_state(
            STATE_APPROVED, now=NOW, link_expires_at=PAST, grant_expires_at=FUTURE
        )
        == STATE_APPROVED
    )
    assert (
        derive_state(STATE_APPROVED, now=NOW, grant_expires_at=PAST) == STATE_EXPIRED
    )


@pytest.mark.parametrize(
    "state",
    [
        STATE_DENIED,
        STATE_EXPIRED,
        STATE_EXECUTED,
        STATE_COMPLETED,
        STATE_FAILED,
        STATE_CANCELLED,
    ],
)
def test_settled_states_are_reported_as_stored(state: str) -> None:
    assert derive_state(state, now=NOW) == state


@pytest.mark.parametrize("state", ["redeemed", "unknown", "", None])
def test_rows_from_the_old_vocabulary_are_expired(state: str | None) -> None:
    """A ``redeemed`` row cannot be decided or executed any more."""
    assert derive_state(state, now=NOW) == STATE_EXPIRED


def test_only_pending_is_decidable() -> None:
    assert DECIDABLE == {STATE_PENDING}
    assert can_decide(STATE_PENDING, now=NOW, link_expires_at=FUTURE)
    assert not can_decide(STATE_PENDING, now=NOW, link_expires_at=PAST)
    assert not can_decide(STATE_APPROVED, now=NOW, link_expires_at=FUTURE)


def test_execution_needs_an_open_grant_and_a_remaining_count() -> None:
    common = {
        "now": NOW,
        "grant_expires_at": FUTURE,
        "executions": 0,
        "max_executions": 1,
    }

    assert can_execute(STATE_APPROVED, **common)
    assert not can_execute(STATE_PENDING, **common)
    assert not can_execute(STATE_DENIED, **common)
    assert not can_execute(STATE_APPROVED, **{**common, "grant_expires_at": PAST})
    assert not can_execute(STATE_APPROVED, **{**common, "executions": 1})
    assert can_execute(STATE_APPROVED, **{**common, "max_executions": 2})


def test_terminal_states_are_a_closed_set() -> None:
    assert TERMINAL == {
        STATE_DENIED,
        STATE_EXPIRED,
        STATE_COMPLETED,
        STATE_FAILED,
        STATE_CANCELLED,
    }
    assert set(STATES) - TERMINAL == {
        STATE_PENDING,
        STATE_APPROVED,
        STATE_EXECUTED,
    }
