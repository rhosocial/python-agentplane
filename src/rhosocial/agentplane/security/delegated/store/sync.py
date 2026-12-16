# src/rhosocial/agentplane/security/delegated/store/sync.py

"""Sync delegated-link store. Never imports ``store/async_.py``.

The framework ships an in-memory implementation for tests; a deployment
supplies a shared (e.g. Redis / SQL) implementation behind the same protocol.

A link is issued, decided, executed and finished: each step is its own
audited transition, and there is no way to skip the decision.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Protocol, runtime_checkable

from ....errors import StateConflict, ValidationError
from ..base import (
    DECISION_APPROVE,
    DECISIONS,
    ERROR_MESSAGE_LIMIT,
    EVENT_CANCELLED,
    EVENT_COMPLETED,
    EVENT_CREATED,
    EVENT_DECIDED,
    EVENT_EXECUTED,
    EVENT_FAILED,
    RESULT_PAYLOAD,
    STATE_APPROVED,
    STATE_CANCELLED,
    STATE_COMPLETED,
    STATE_DENIED,
    STATE_EXECUTED,
    STATE_EXPIRED,
    STATE_FAILED,
    STATE_PENDING,
    DecisionOutcome,
    DelegatedLink,
    Delegation,
    DelegationEvent,
    ExecutionOutcome,
    LinkStatus,
    UsageEntry,
    derive_state,
    params_digest,
    params_match,
    resolve_reasons,
)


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
        requester: str | None = None,
        reason_codes: Sequence[str] | None = None,
        **fields: Any,
    ) -> DelegatedLink: ...

    def check(self, token: str, *, subject: str | None = None) -> Delegation | None: ...

    def decide(
        self,
        token: str,
        *,
        decision: str,
        subject: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> DecisionOutcome | None: ...

    def execute(
        self,
        token: str,
        *,
        subject: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ExecutionOutcome | None: ...

    def finish(
        self,
        token: str,
        *,
        ok: bool,
        result: Any = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> LinkStatus | None: ...

    def status(self, token: str, *, requester: str | None = None) -> LinkStatus | None: ...

    def view_result(self, token: str, *, subject: str | None = None) -> Any: ...

    def cancel(
        self, token: str, *, subject: str | None = None, reason: str = ""
    ) -> LinkStatus | None: ...

    def events(self, token: str) -> tuple[DelegationEvent, ...]: ...

    def state(self, token: str) -> str | None: ...

    def record_elicitation(self, token: str, *, session: str) -> None:
        """Note that a URL elicitation for ``token`` went out on ``session``.

        Same semantics as the async twin's method: written only after the host
        answered, first session wins, unknown tokens are ignored. The sync
        track serves no MCP tools, so nothing here elicits today; the contract
        stays paired so an application that adds a sync shell does not have to
        reshape it.
        """
        ...

    def claim_elicitation_completion(self, token: str, *, session: str) -> bool:
        """Take the one completion notification ``token`` owes ``session``."""
        ...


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
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._usages: dict[str, UsageEntry] = {entry.purpose: entry for entry in usages}
        self._records: dict[str, dict[str, Any]] = {}
        self._base_url = base_url.rstrip("/")
        self._endpoint = endpoint.rstrip("/")
        self._lock = threading.Lock()
        self._clock = clock

    def _now(self) -> datetime:
        return self._clock() if self._clock is not None else _now()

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
        requester: str | None = None,
        reason_codes: Sequence[str] | None = None,
        **fields: Any,
    ) -> DelegatedLink:
        entry = self._usages.get(purpose)
        if entry is None:
            raise ValueError(f"unregistered purpose: {purpose}")
        reasons = resolve_reasons(entry, reason_codes)
        ttl = ttl_seconds if ttl_seconds is not None else entry.ttl_seconds
        token = uuid.uuid4().hex
        now = self._now()
        expires = now + timedelta(seconds=ttl)
        with self._lock:
            self._records[token] = {
                "token": token,
                "purpose": purpose,
                "subject": subject,
                "requester": requester,
                "expires_at": expires,
                "state": STATE_PENDING,
                "fields": dict(fields),
                "reasons": reasons,
                "result_mode": entry.result_mode,
                "max_executions": entry.max_executions,
                "executions": 0,
                "events": [],
            }
            self._append(self._records[token], EVENT_CREATED, actor=requester)
        return DelegatedLink(
            uuid=token,
            url=f"{self._base_url}{self._endpoint}/{token}",
            expires_at=expires,
        )

    def check(self, token: str, *, subject: str | None = None) -> Delegation | None:
        rec = self._records.get(token)
        if rec is None or rec["state"] != STATE_PENDING:
            return None
        if rec["expires_at"] <= self._now():
            return None
        entry = self._usages.get(rec["purpose"])
        if entry is None:
            return None
        if entry.subject_binding and (subject is None or subject != rec["subject"]):
            return None
        return _build(token, rec, entry)

    def decide(
        self,
        token: str,
        *,
        decision: str,
        subject: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> DecisionOutcome | None:
        if decision not in DECISIONS:
            raise ValidationError("decision must be approve or deny", details={"field": "decision"})
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return None
            entry = self._usages.get(rec["purpose"])
            if entry is None:
                return None
            now = self._now()
            effective = derive_state(
                rec["state"],
                now=now,
                link_expires_at=rec["expires_at"],
                grant_expires_at=rec.get("grant_expires_at"),
            )
            if effective == STATE_EXPIRED:
                return None
            if entry.subject_binding and (subject is None or subject != rec["subject"]):
                return None
            if effective != STATE_PENDING:
                raise StateConflict(
                    "this link was already decided",
                    details={"state": effective, "reason": "decided"},
                )
            covered = dict(params if params is not None else rec.get("fields") or {})
            grant = (
                now + timedelta(seconds=entry.grant_ttl_seconds)
                if decision == DECISION_APPROVE
                else None
            )
            rec.update(
                state=STATE_APPROVED if decision == DECISION_APPROVE else STATE_DENIED,
                decision=decision,
                decided_at=now,
                decided_subject=subject,
                approved_params=covered if decision == DECISION_APPROVE else None,
                approved_params_digest=(
                    params_digest(covered) if decision == DECISION_APPROVE else None
                ),
                grant_expires_at=grant,
            )
            self._append(rec, EVENT_DECIDED, subject=subject, detail={"decision": decision})
            return DecisionOutcome(
                token=token,
                state=rec["state"],
                decision=decision,
                decided_at=now,
                grant_expires_at=grant,
            )

    def execute(
        self,
        token: str,
        *,
        subject: str | None = None,
        params: Mapping[str, Any] | None = None,
    ) -> ExecutionOutcome | None:
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return None
            entry = self._usages.get(rec["purpose"])
            if entry is None:
                return None
            now = self._now()
            effective = derive_state(
                rec["state"],
                now=now,
                link_expires_at=rec["expires_at"],
                grant_expires_at=rec.get("grant_expires_at"),
            )
            if effective == STATE_EXPIRED:
                return None
            if entry.subject_binding and (subject is None or subject != rec["subject"]):
                return None
            if effective != STATE_APPROVED:
                raise StateConflict(
                    "this link is not approved for execution",
                    details={"state": effective},
                )
            if rec.get("executions", 0) >= rec.get("max_executions", 1):
                raise StateConflict(
                    "this link has used every execution it was granted",
                    details={"state": effective, "executions": rec.get("executions", 0)},
                )
            covered = dict(params if params is not None else rec.get("fields") or {})
            if not params_match(rec.get("approved_params"), covered):
                raise StateConflict(
                    "the parameters differ from what was approved",
                    details={"reason": "params_mismatch"},
                )
            rec["state"] = STATE_EXECUTED
            rec["executions"] = rec.get("executions", 0) + 1
            rec["executed_at"] = now
            self._append(rec, EVENT_EXECUTED, subject=subject)
            return ExecutionOutcome(
                token=token,
                state=STATE_EXECUTED,
                executions=rec["executions"],
                started_at=now,
            )

    def finish(
        self,
        token: str,
        *,
        ok: bool,
        result: Any = None,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> LinkStatus | None:
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return None
            if rec["state"] != STATE_EXECUTED:
                raise StateConflict(
                    "only an executed link can be finished",
                    details={"state": rec["state"]},
                )
            entry = self._usages.get(rec["purpose"])
            now = self._now()
            message = error_message[:ERROR_MESSAGE_LIMIT] if error_message else None
            rec["state"] = STATE_COMPLETED if ok else STATE_FAILED
            rec["finished_at"] = now
            rec["error_code"] = error_code if not ok else None
            rec["error_message"] = message if not ok else None
            if ok and rec.get("result_mode") == RESULT_PAYLOAD and entry is not None:
                rec["result_payload"] = result
                rec["result_expires_at"] = now + timedelta(seconds=entry.result_ttl_seconds)
            self._append(
                rec,
                EVENT_COMPLETED if ok else EVENT_FAILED,
                detail=(
                    {"error_code": error_code, "error_message": message} if error_code else None
                ),
            )
            return self.status(token, requester=rec.get("requester"))

    def status(self, token: str, *, requester: str | None = None) -> LinkStatus | None:
        rec = self._records.get(token)
        if rec is None:
            return None
        now = self._now()
        state = derive_state(
            rec["state"],
            now=now,
            link_expires_at=rec["expires_at"],
            grant_expires_at=rec.get("grant_expires_at"),
        )
        is_requester = rec.get("requester") in (None, requester)
        result = None
        available = False
        if rec.get("result_mode") == RESULT_PAYLOAD and is_requester:
            expires = rec.get("result_expires_at")
            available = (
                rec.get("result_payload") is not None
                and rec.get("result_viewed_at") is None
                and (expires is None or now < expires)
            )
            if available:
                result = rec.get("result_payload")
        return LinkStatus(
            token=token,
            state=state,
            purpose=str(rec["purpose"]),
            subject=rec.get("subject"),
            requester=rec.get("requester"),
            decision=rec.get("decision"),
            error_code=rec.get("error_code"),
            error_message=rec.get("error_message"),
            link_expires_at=rec.get("expires_at"),
            grant_expires_at=rec.get("grant_expires_at"),
            executions=rec.get("executions", 0),
            max_executions=rec.get("max_executions", 1),
            result_mode=str(rec.get("result_mode") or "none"),
            result_available=available,
            result=result,
            fields=dict(rec.get("fields") or {}),
        )

    def view_result(self, token: str, *, subject: str | None = None) -> Any:
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return None
            entry = self._usages.get(rec["purpose"])
            if entry is not None and entry.subject_binding:
                if subject is None or subject != rec["subject"]:
                    return None
            now = self._now()
            expires = rec.get("result_expires_at")
            if (
                rec.get("result_mode") != RESULT_PAYLOAD
                or rec.get("result_payload") is None
                or rec.get("result_viewed_at") is not None
                or (expires is not None and now >= expires)
            ):
                return None
            rec["result_viewed_at"] = now
            return rec.get("result_payload")

    def cancel(
        self, token: str, *, subject: str | None = None, reason: str = ""
    ) -> LinkStatus | None:
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return None
            now = self._now()
            effective = derive_state(
                rec["state"],
                now=now,
                link_expires_at=rec["expires_at"],
                grant_expires_at=rec.get("grant_expires_at"),
            )
            if effective not in (STATE_PENDING, STATE_APPROVED):
                raise StateConflict(
                    "only a pending or approved link can be cancelled",
                    details={"state": effective},
                )
            rec["state"] = STATE_CANCELLED
            rec["cancelled_at"] = now
            self._append(
                rec,
                EVENT_CANCELLED,
                subject=subject,
                detail={"reason": reason} if reason else None,
            )
            return self.status(token, requester=rec.get("requester"))

    def events(self, token: str) -> tuple[DelegationEvent, ...]:
        rec = self._records.get(token)
        if rec is None:
            return ()
        return tuple(rec.get("events") or ())

    def state(self, token: str) -> str | None:
        rec = self._records.get(token)
        if rec is None:
            return None
        if rec["state"] == STATE_PENDING and rec["expires_at"] <= self._now():
            return STATE_EXPIRED
        return str(rec["state"])

    def record_elicitation(self, token: str, *, session: str) -> None:
        """Remember which conversation was actually asked to present the link."""
        if not session:
            return
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return
            rec.setdefault("elicitation_session", session)

    def claim_elicitation_completion(self, token: str, *, session: str) -> bool:
        """True exactly once, for the session the elicitation was delivered to."""
        if not session:
            return False
        with self._lock:
            rec = self._records.get(token)
            if rec is None:
                return False
            if rec.get("elicitation_session") != session:
                return False
            if rec.get("elicitation_notified_at") is not None:
                return False
            rec["elicitation_notified_at"] = self._now()
            return True

    def _append(
        self,
        rec: Mapping[str, Any],
        event: str,
        *,
        actor: str | None = None,
        subject: str | None = None,
        detail: Mapping[str, Any] | None = None,
    ) -> None:
        events = rec.setdefault("events", [])
        events.append(
            DelegationEvent(
                token=str(rec.get("token") or ""),
                event=event,
                at=self._now(),
                actor=actor,
                subject=subject,
                detail=dict(detail) if detail else None,
            )
        )


def _build(token: str, rec: Mapping[str, Any], entry: UsageEntry) -> Delegation:
    return Delegation(
        uuid=token,
        purpose=str(rec["purpose"]),
        fields=dict(rec.get("fields") or {}),
        subject=rec.get("subject"),
        usage=entry,
        expires_at=rec.get("expires_at"),
        reasons=rec.get("reasons"),
        state=str(rec.get("state") or STATE_PENDING),
        requester=rec.get("requester"),
        grant_expires_at=rec.get("grant_expires_at"),
        result_mode=str(rec.get("result_mode") or "none"),
        executions=rec.get("executions", 0),
        max_executions=rec.get("max_executions", 1),
        decided_at=rec.get("decided_at"),
        decided_subject=rec.get("decided_subject"),
        approved_params_digest=rec.get("approved_params_digest"),
    )
