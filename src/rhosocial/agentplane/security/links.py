# src/rhosocial/agentplane/security/links.py

"""Delegated Action Link: one URL, one purpose, one redemption.

The operator-level mode agreed for the family: a service signs a short-TTL
link so a second party can perform exactly one action through a browser
without holding a long-lived credential. Structural properties (v0
frozen-surface):

* short TTL -- issued and consumed inside a small window, minted fresh
  each time;
* jti with single redemption, and the ledger stores a **hash** of the jti,
  never the identifier itself;
* purpose binding -- the link checks against the purpose the redeemer
  expected, so a link minted for intent A cannot be replayed at intent B;
* a post-redemption verification hook (TOTP/WebAuthn at U2 via Keycloak)
  where the formal version plugs in. v0 keeps the hook and no more.

Signature is HMAC-SHA256 over a compact base64url payload. This is an
in-process primitive, deliberately not a JWT: no discovery, no key
distribution, one signer, one audience -- use cases are links the same
process later redeems.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import time
from abc import ABC, abstractmethod
from base64 import urlsafe_b64decode, urlsafe_b64encode
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from ..core.errors import AgentplaneError

SecondCheck = Callable[["LinkClaims"], Awaitable[None]]


class LinkInvalid(AgentplaneError):
    """Malformed token, tampered signature, or wrong purpose (400 family)."""

    code = "invalid_link"


class LinkExpired(AgentplaneError):
    """Signature valid, but past the issued TTL (410 family)."""

    code = "link_expired"


class LinkAlreadyRedeemed(LinkInvalid):
    """Signature valid, but this jti has been consumed once already."""

    code = "duplicate_resource"


@dataclass(frozen=True)
class LinkClaims:
    """What a verified link attests."""

    jti: str
    purpose: str
    subject: str
    issued_at: float
    expires_at: float


@dataclass(frozen=True)
class SignedLink:
    """What :meth:`LinkSigner.issue` hands back: the token plus its claims."""

    token: str
    claims: LinkClaims


class RedeemStore(ABC):
    """Single-redemption ledger. Implementations store a *hash* of the jti.

    Atomicity contract: exactly one concurrent claim per identifier
    succeeds; a second concurrent claim of the same identifier must fail.
    """

    @abstractmethod
    async def claim(self, jti_hash: str, now_ts: float) -> bool:
        """Claim the identifier once; ``False`` means already consumed."""


class InMemoryRedeemStore(RedeemStore):
    """Process-local ledger for demos and tests; no persistence promises."""

    def __init__(self) -> None:
        self._claimed: set[str] = set()

    async def claim(self, jti_hash: str, now_ts: float) -> bool:
        if jti_hash in self._claimed:
            return False
        self._claimed.add(jti_hash)
        return True


class LinkSigner:
    """Issue and verify delegated action links."""

    def __init__(
        self,
        secret: bytes,
        *,
        store: RedeemStore | None = None,
        ttl_seconds: float = 300.0,
    ) -> None:
        if not secret:
            raise LinkInvalid("link signing secret must not be empty")
        self._secret = secret
        self._store = store
        self._ttl_seconds = ttl_seconds

    def issue(
        self,
        *,
        purpose: str,
        subject: str,
        ttl_seconds: float | None = None,
        now: float | None = None,
    ) -> SignedLink:
        """Mint a fresh link: new jti every call, TTL bound into the payload."""
        now_ts = time.time() if now is None else now
        ttl = self._ttl_seconds if ttl_seconds is None else ttl_seconds
        claims = LinkClaims(
            jti=secrets.token_urlsafe(16),
            purpose=purpose,
            subject=subject,
            issued_at=now_ts,
            expires_at=now_ts + ttl,
        )
        payload = urlsafe_b64encode(
            json.dumps(_serialize(claims), separators=(",", ":")).encode()
        ).decode()
        signature = self._sign(payload)
        return SignedLink(token=f"{payload}.{signature}", claims=claims)

    def parse(
        self,
        token: str,
        *,
        purpose: str | None = None,
        now: float | None = None,
    ) -> LinkClaims:
        """Verify signature, TTL and (optional) purpose; return the claims.

        Failures are distinguished so callers can answer honestly: a bad
        signature is an untrustable token (LinkInvalid), an expired one
        means "ask for a fresh link" (LinkExpired), a purpose mismatch means
        "this link was minted for a different action" (LinkInvalid).
        """
        try:
            payload, _, signature = token.partition(".")
            if not payload or not signature:
                raise ValueError("missing payload or signature")
            expected = self._sign(payload)
            if not hmac.compare_digest(signature, expected):
                raise ValueError("signature mismatch")
            claims = LinkClaims(**_deserialize(json.loads(urlsafe_b64decode(payload))))
        except (ValueError, TypeError, json.JSONDecodeError):
            raise LinkInvalid("link is malformed or tampered") from None
        now_ts = time.time() if now is None else now
        if now_ts >= claims.expires_at:
            raise LinkExpired("link has expired; request a fresh one")
        if purpose is not None and claims.purpose != purpose:
            raise LinkInvalid(f"link purpose {claims.purpose!r} does not match {purpose!r}")
        return claims

    async def redeem(
        self,
        token: str,
        *,
        purpose: str | None = None,
        now: float | None = None,
        second_check: SecondCheck | None = None,
    ) -> LinkClaims:
        """Consume a link: verify, burn the jti, then run the check hook.

        Order is deliberate, fail-closed: the jti is burned *before* the
        second check runs, so a failing or missing verification cannot leave
        a link both unverified and re-usable.
        """
        claims = self.parse(token, purpose=purpose, now=now)
        if self._store is not None:
            jti_hash = hashlib.sha256(claims.jti.encode()).hexdigest()
            if not await self._store.claim(jti_hash, time.time() if now is None else now):
                raise LinkAlreadyRedeemed(claims.jti)
        if second_check is None:

            second_check = _noop_check
        await second_check(claims)
        return claims

    def _sign(self, payload: str) -> str:
        digest = hmac.new(self._secret, payload.encode(), hashlib.sha256).digest()
        return urlsafe_b64encode(digest).decode()


async def _noop_check(claims: LinkClaims) -> None:
    """v0 default second check: none. Formal TOTP/WebAuthn lands at U2."""


def _serialize(claims: LinkClaims) -> dict[str, Any]:
    return {
        "jti": claims.jti,
        "purpose": claims.purpose,
        "subject": claims.subject,
        "issued_at": claims.issued_at,
        "expires_at": claims.expires_at,
    }


def _deserialize(raw: dict[str, Any]) -> dict[str, Any]:
    keys = {"jti", "purpose", "subject", "issued_at", "expires_at"}
    if set(raw) != keys:
        raise ValueError(f"unexpected link payload keys: {sorted(raw)}")
    return raw
