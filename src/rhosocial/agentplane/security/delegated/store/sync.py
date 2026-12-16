# src/rhosocial/agentplane/security/delegated/store/sync.py

"""Sync delegated-link store. Never imports ``store/async_.py``.

The framework ships an in-memory implementation for tests; a deployment
supplies a shared (e.g. Redis / SQL) implementation behind the same protocol.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable

from ..base import DelegatedLink, Delegation, UsageEntry, resolve_reasons


@runtime_checkable
class DelegatedLinkStore(Protocol):
    """Persistence contract for delegated links (sync)."""

    def register_usage(self, entry: UsageEntry) -> None: ...

    def get_usage(self, purpose: str) -> UsageEntry | None: ...

    def list_usages(self) -> tuple[UsageEntry, ...]: ...

    def issue(
        self,
        *,
        purpose: str,
        ttl_seconds: int | None = None,
        subject: str | None = None,
        reason_codes: Sequence[str] | None = None,
        **fields: Any,
    ) -> DelegatedLink: ...

    def check(self, token: str, *, subject: str | None = None) -> Delegation | None: ...

    def redeem(self, token: str, *, subject: str | None = None) -> Delegation | None: ...

    def state(self, token: str) -> str | None: ...


def _now() -> datetime:
    return datetime.now(timezone.utc)


class InMemoryDelegatedLinkStore:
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
        self._lock = threading.Lock()

    def register_usage(self, entry: UsageEntry) -> None:
        with self._lock:
            self._usages[entry.purpose] = entry

    def get_usage(self, purpose: str) -> UsageEntry | None:
        return self._usages.get(purpose)

    def list_usages(self) -> tuple[UsageEntry, ...]:
        return tuple(self._usages.values())

    def issue(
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
        with self._lock:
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

    def check(self, token: str, *, subject: str | None = None) -> Delegation | None:
        rec = self._records.get(token)
        if rec is None or rec["state"] != "pending" or rec["expires_at"] <= _now():
            return None
        entry = self._usages.get(rec["purpose"])
        if entry is None:
            return None
        if entry.subject_binding and (subject is None or subject != rec["subject"]):
            return None
        return _build(token, rec, entry)

    def redeem(self, token: str, *, subject: str | None = None) -> Delegation | None:
        with self._lock:
            delegation = self.check(token, subject=subject)
            if delegation is None:
                return None
            rec = self._records[token]
            if rec["state"] != "pending":  # single redemption under the lock
                return None
            rec["state"] = "redeemed"
            return delegation

    def state(self, token: str) -> str | None:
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
