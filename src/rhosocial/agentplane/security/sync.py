# src/rhosocial/agentplane/security/sync.py

"""Sync Principal resolvers and rate limiters.

Never imports ``security/async_.py``. Implementations are process-local and
suitable for tests/dev; a deployment injects its own resolver/limiter behind
the same protocols.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Mapping
from typing import Protocol, runtime_checkable

from .base import Principal, RateLimit


@runtime_checkable
class PrincipalResolver(Protocol):
    def resolve(self, credential: str | None) -> Principal | None: ...


class InMemoryUserDirectory:
    """Map a bearer credential to a Principal. Tests/dev only."""

    def __init__(self, principals: Mapping[str, Principal]) -> None:
        self._principals = dict(principals)

    def resolve(self, credential: str | None) -> Principal | None:
        if not credential:
            return None
        return self._principals.get(credential)


@runtime_checkable
class RateLimiter(Protocol):
    def allow(self, key: str, limit: RateLimit) -> bool: ...


class InMemoryRateLimiter:
    """Process-local fixed-window counter. Tests/dev only."""

    def __init__(self) -> None:
        self._hits: dict[tuple[str, int], int] = {}
        self._lock = threading.Lock()

    def allow(self, key: str, limit: RateLimit) -> bool:
        bucket = int(time.monotonic() // limit.window_seconds)
        slot = (key, bucket)
        with self._lock:
            for old in [item for item in self._hits if item[0] == key and item[1] != bucket]:
                self._hits.pop(old, None)
            used = self._hits.get(slot, 0)
            if used >= limit.limit:
                return False
            self._hits[slot] = used + 1
            return True
