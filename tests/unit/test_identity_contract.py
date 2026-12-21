# tests/unit/test_identity_contract.py
"""T3/T4: credential ownership and call attribution as value-object contracts.

No network and no identity provider: issuer sets and the callee's acceptance
decision are plain data, so the invariants are checked exhaustively.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from rhosocial.agentplane import Unauthenticated

ISSUER = "https://id.example"
OTHER_ISSUER = "https://unrelated.example"


# --- T3: a credential must belong to the callee's identity system ------------


@dataclass(frozen=True)
class IdentitySystem:
    name: str
    issuers: frozenset[str]


@dataclass(frozen=True)
class Credential:
    issuer: str
    subject: str = "service"


@dataclass(frozen=True)
class ServiceCall:
    """One service-to-service call, described without any transport."""

    callee: IdentitySystem
    credential: Credential

    def call(self) -> str:
        if self.credential.issuer not in self.callee.issuers:
            raise Unauthenticated(
                f"credential issuer {self.credential.issuer!r} is not trusted by "
                f"{self.callee.name!r}",
                details={"issuer": self.credential.issuer, "callee": self.callee.name},
            )
        return self.credential.subject


def _callee(*issuers: str) -> IdentitySystem:
    return IdentitySystem("runs", frozenset(issuers))


@pytest.mark.parametrize("issuer", [ISSUER, f"{ISSUER}/tenant"])
def test_t3_a_credential_from_a_callee_issuer_is_accepted(issuer: str) -> None:
    callee = _callee(ISSUER, f"{ISSUER}/tenant")

    assert ServiceCall(callee, Credential(issuer)).call() == "service"


def test_t3_a_credential_from_an_unrelated_issuer_is_refused() -> None:
    with pytest.raises(Unauthenticated) as caught:
        ServiceCall(_callee(ISSUER), Credential(OTHER_ISSUER)).call()

    assert caught.value.details == {"issuer": OTHER_ISSUER, "callee": "runs"}


# --- T4: identity equality alone does not attribute a call ------------------


@dataclass(frozen=True)
class UserToken:
    subject: str


@dataclass(frozen=True)
class CallAttribution:
    """Who made a call, and whether the callee accepted the forwarded user."""

    caller: str
    forwarded: UserToken | None
    callee_accepts_forwarded: bool

    def attr(self) -> str | None:
        """The user this call is attributed to, or ``None`` when unattributed."""
        if self.forwarded is None or not self.callee_accepts_forwarded:
            return None
        return self.forwarded.subject


@pytest.mark.parametrize(
    ("forwarded", "accepted", "expected"),
    [
        (None, False, None),
        (None, True, None),
        (UserToken("alice"), False, None),
        (UserToken("alice"), True, "alice"),
    ],
)
def test_t4_attribution_needs_a_forwarded_token_the_callee_accepts(
    forwarded: UserToken | None,
    accepted: bool,
    expected: str | None,
) -> None:
    call = CallAttribution(
        caller="alice",
        forwarded=forwarded,
        callee_accepts_forwarded=accepted,
    )

    assert call.attr() == expected


def test_t4_equal_identity_alone_does_not_attribute_a_call() -> None:
    # The caller and the forwarded subject are the same string, but the callee
    # has not accepted the forwarded token: the call stays unattributed.
    call = CallAttribution(
        caller="alice",
        forwarded=UserToken("alice"),
        callee_accepts_forwarded=False,
    )

    assert call.attr() is None
