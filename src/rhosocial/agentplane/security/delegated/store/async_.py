# src/rhosocial/agentplane/security/delegated/store/async_.py

"""Async delegated-link store. Never imports ``store/sync.py``."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable

from ..base import DelegatedLink, Delegation, UsageEntry, resolve_reasons


@runtime_checkable
class AsyncDelegatedLinkStore(Protocol):
    """Persistence contract for delegated links (async); same method names."""

    async def register_usage(self, entry: UsageEntry) -> None: ...

    async def get_usage(self, purpose: str) -> UsageEntry | None: ...

    async def list_usages(self) -> tuple[UsageEntry, ...]: ...

    async def issue(
        self,
        *,
        purpose: str,
        ttl_seconds: int | None = None,
        subject: str | None = None,
        reason_codes: Sequence[str] | None = None,
        **fields: Any,
    ) -> DelegatedLink: ...

    async def check(self, token: str, *, subject: str | None = None) -> Delegation | None: ...

    async def redeem(self, token: str, *, subject: str | None = None) -> Delegation | None: ...

    async def state(self, token: str) -> str | None: ...


def _now() -> datetime:
    return datetime.now(timezone.utc)


class AsyncInMemoryDelegatedLinkStore:
    """Process-local store for tests. Not shared across processes."""

    def __init__(
        self,
        *,
        base_url: str = "",
        endpoint: str = "/auth/delegated",
        usages: Iterable[UsageEntry] = (),
    ) -> None:
        self._usages: dict[str, UsageEntry] = {entry.purpose: entry for entry in usages}
        self._records: dict[str, dict[str, Any]] = {}
        self._base_url = base_url.rstrip("/")
        self._endpoint = endpoint.rstrip("/")
        self._lock = asyncio.Lock()

    async def register_usage(self, entry: UsageEntry) -> None:
        async with self._lock:
            self._usages[entry.purpose] = entry

    async def get_usage(self, purpose: str) -> UsageEntry | None:
        return self._usages.get(purpose)

    async def list_usages(self) -> tuple[UsageEntry, ...]:
        return tuple(self._usages.values())

    async def issue(
        self,
        *,
        purpose: str,
        ttl_seconds: int | None = None,
        subject: str | None = None,
        reason_codes: Sequence[str] | None = None,
        **fields: Any,
    ) -> DelegatedLink:
        entry = self._usages.get(purpose)
        if entry is None:
            raise ValueError(f"unregistered purpose: {purpose}")
        reasons = resolve_reasons(entry, reason_codes)
        ttl = ttl_seconds if ttl_seconds is not None else entry.ttl_seconds
        token = uuid.uuid4().hex
        expires = _now() + timedelta(seconds=ttl)
        async with self._lock:
            self._records[token] = {
                "purpose": purpose,
                "subject": subject,
                "expires_at": expires,
                "state": "pending",
                "fields": dict(fields),
                "reasons": reasons,
            }
        return DelegatedLink(
            uuid=token,
            url=f"{self._base_url}{self._endpoint}/{token}",
            expires_at=expires,
        )

    async def check(self, token: str, *, subject: str | None = None) -> Delegation | None:
        rec = self._records.get(token)
        if rec is None or rec["state"] != "pending" or rec["expires_at"] <= _now():
            return None
        entry = self._usages.get(rec["purpose"])
        if entry is None:
            return None
        if entry.subject_binding and (subject is None or subject != rec["subject"]):
            return None
        return _build(token, rec, entry)

    async def redeem(self, token: str, *, subject: str | None = None) -> Delegation | None:
        async with self._lock:
            delegation = await self.check(token, subject=subject)
            if delegation is None:
                return None
            rec = self._records[token]
            if rec["state"] != "pending":
                return None
            rec["state"] = "redeemed"
            return delegation

    async def state(self, token: str) -> str | None:
        rec = self._records.get(token)
        if rec is None:
            return None
        if rec["state"] == "pending" and rec["expires_at"] <= _now():
            return "expired"
        return str(rec["state"])


def _build(token: str, rec: Mapping[str, Any], entry: UsageEntry) -> Delegation:
    return Delegation(
        uuid=token,
        purpose=str(rec["purpose"]),
        fields=dict(rec.get("fields") or {}),
        subject=rec.get("subject"),
        usage=entry,
        expires_at=rec.get("expires_at"),
        reasons=rec.get("reasons"),
    )
