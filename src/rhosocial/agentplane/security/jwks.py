# src/rhosocial/agentplane/security/jwks.py

"""Async JWKS cache: TTL, ``kid`` rotation, single-flight, bounded failures.

A resource server must not call the issuer on every request. The cache is the
whole point: an expired cache is never served (a rotated key set must be
noticed), but a network blip with a live cache must not fail the request.

The failure paths are the design:
* a ``kid`` miss refreshes once and then rejects; the negative result is
  cached briefly so bogus tokens cannot drive a fetch flood;
* concurrent misses produce one fetch: the freshness check is re-made inside
  the lock, not only before it;
* ``Cache-Control: max-age`` is clamped into a safe band.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable
from typing import Any

import httpx
import jwt

DEFAULT_TIMEOUT_SECONDS = 5.0
DEFAULT_TTL_SECONDS = 300.0
DEFAULT_MIN_TTL_SECONDS = 60.0
DEFAULT_MAX_TTL_SECONDS = 3600.0
DEFAULT_NEGATIVE_TTL_SECONDS = 30.0


def _parse_keys(payload: dict[str, Any]) -> dict[str, jwt.PyJWK]:
    keys: dict[str, jwt.PyJWK] = {}
    for entry in payload.get("keys", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("use") not in (None, "sig"):
            continue
        try:
            key = jwt.PyJWK.from_dict(entry, algorithm=entry.get("alg"))
        except Exception:  # noqa: BLE001 - an unusable entry is skipped, not fatal
            continue
        kid = key.key_id or entry.get("kid")
        if kid:
            keys[str(kid)] = key
    return keys


class AsyncJwksCache:
    """An async, bounded JWKS cache for the async track."""

    def __init__(
        self,
        jwks_uri: str,
        *,
        client: httpx.AsyncClient | None = None,
        ttl_seconds: float = DEFAULT_TTL_SECONDS,
        min_ttl_seconds: float = DEFAULT_MIN_TTL_SECONDS,
        max_ttl_seconds: float = DEFAULT_MAX_TTL_SECONDS,
        negative_ttl_seconds: float = DEFAULT_NEGATIVE_TTL_SECONDS,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not jwks_uri:
            raise ValueError("jwks_uri is required")
        self.jwks_uri = jwks_uri
        self._client = client or httpx.AsyncClient(timeout=timeout_seconds)
        self._owns_client = client is None
        self._clock = clock
        self._ttl = ttl_seconds
        self._min_ttl = min_ttl_seconds
        self._max_ttl = max_ttl_seconds
        self._negative_ttl = negative_ttl_seconds
        self._keys: dict[str, jwt.PyJWK] | None = None
        self._expires_at = 0.0
        self._attempted: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._last_error: Exception | None = None
        self.fetch_count = 0

    @property
    def last_error(self) -> Exception | None:
        return self._last_error

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def get_key(self, kid: str | None) -> jwt.PyJWK | None:
        if self._keys is None or self._clock() >= self._expires_at:
            await self._refresh(reason="expired")
        keys = self._keys
        if not keys:
            return None
        if kid is None:
            return next(iter(keys.values())) if len(keys) == 1 else None
        key = keys.get(kid)
        if key is not None:
            return key
        if self._negative_active(kid):
            return None
        await self._refresh(reason="kid-miss", kid=kid)
        key = self._keys.get(kid) if self._keys else None
        return key

    def _negative_active(self, kid: str) -> bool:
        until = self._attempted.get(kid)
        if until is None:
            return False
        if self._clock() >= until:
            self._attempted.pop(kid, None)
            return False
        return True

    async def _refresh(self, *, reason: str, kid: str | None = None) -> None:
        async with self._lock:
            now = self._clock()
            if kid is not None:
                if self._negative_active(kid):
                    return
                self._attempted[kid] = now + self._negative_ttl
            elif self._keys is not None and now < self._expires_at:
                return

            self.fetch_count += 1
            try:
                response = await self._client.get(self.jwks_uri)
                response.raise_for_status()
                payload = response.json()
                keys = _parse_keys(payload)
            except Exception as exc:  # noqa: BLE001 - degrade, never fail a live cache
                self._last_error = exc
                if self._keys is not None and self._clock() >= self._expires_at:
                    self._keys = None
                return

            self._keys = keys
            self._expires_at = self._clock() + self._effective_ttl(response)
            self._last_error = None

    def _effective_ttl(self, response: httpx.Response) -> float:
        raw = response.headers.get("cache-control", "")
        for directive in raw.split(","):
            name, _, value = directive.strip().partition("=")
            if name.lower() != "max-age":
                continue
            try:
                ttl = float(value)
            except ValueError:
                break
            return min(self._max_ttl, max(self._min_ttl, ttl))
        return self._ttl
