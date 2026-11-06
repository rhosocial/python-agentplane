# tests/test_security_links.py
"""Delegated action links: sign, verify, burn once, purpose-bound."""

from __future__ import annotations

import time

import pytest

from rhosocial.agentplane.security.links import (
    InMemoryRedeemStore,
    LinkAlreadyRedeemed,
    LinkClaims,
    LinkExpired,
    LinkInvalid,
    LinkSigner,
)


def signer() -> LinkSigner:
    return LinkSigner(b"unit-test-secret", store=InMemoryRedeemStore())


def test_issue_and_parse_roundtrip() -> None:
    s = signer()
    link = s.issue(purpose="invite.accept", subject="u-1", ttl_seconds=60)
    claims = s.parse(link.token, purpose="invite.accept", now=link.claims.issued_at + 5)
    assert claims.jti == link.claims.jti
    assert claims.subject == "u-1"


def test_expired_link_is_not_a_malformed_link() -> None:
    s = signer()
    link = s.issue(purpose="p", subject="u", ttl_seconds=30)
    now = link.claims.expires_at + 1
    with pytest.raises(LinkExpired):
        s.parse(link.token, now=now)
    with pytest.raises(LinkExpired):
        asyncio_run(s.redeem(link.token, purpose="p", now=now))


def asyncio_run(coro):  # small local alias to keep names tidy in this file
    import asyncio

    return asyncio.run(coro)


def test_purpose_binding() -> None:
    s = signer()
    link = s.issue(purpose="invite.accept", subject="u")
    with pytest.raises(LinkInvalid):
        s.parse(link.token, purpose="password.reset")


def test_tampered_payload_rejected() -> None:
    s = signer()
    link = s.issue(purpose="p", subject="u")
    payload, _, signature = link.token.partition(".")
    payload = payload[:-2] + "xx"  # flip bits in the claims
    with pytest.raises(LinkInvalid):
        s.parse(f"{payload}.{signature}")


def test_single_redemption_via_hash_store() -> None:
    s = signer()
    link = s.issue(purpose="p", subject="u")
    import asyncio

    claims = asyncio.run(s.redeem(link.token))
    assert isinstance(claims, LinkClaims)
    with pytest.raises(LinkAlreadyRedeemed):
        asyncio.run(s.redeem(link.token))
    # A fresh link for the same purpose still redeems: the burn is per jti.
    fresh = s.issue(purpose="p", subject="u")
    asyncio.run(s.redeem(fresh.token))


def test_redeem_fails_closed_after_second_check_failure() -> None:
    import asyncio

    async def rejecting(claims: LinkClaims) -> None:
        raise AssertionError("second check refuses: link must not be reusable")

    s = signer()
    link = s.issue(purpose="p", subject="u")
    with pytest.raises(AssertionError):
        asyncio.run(s.redeem(link.token, second_check=rejecting))
    with pytest.raises(LinkAlreadyRedeemed):
        asyncio.run(s.redeem(link.token))  # burned despite the failed check


def test_link_ttl_default_and_secret_guard() -> None:
    s = LinkSigner(b"k")
    link = s.issue(purpose="p", subject="u")
    assert link.claims.expires_at - link.claims.issued_at == 300.0
    with pytest.raises(LinkInvalid):
        LinkSigner(b"")
    now = time.time()
    assert link.claims.expires_at > now
