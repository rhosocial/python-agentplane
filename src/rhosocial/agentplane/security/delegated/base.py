# src/rhosocial/agentplane/security/delegated/base.py

"""Neutral delegated-link models and pure mapping helpers.

A delegated link is a random uuid (uuid4, unguessable), not a signed token: the
web service holds the record and verifies it by lookup. ``subject_binding``
makes redemption require the same subject the link was issued for.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ...errors import ValidationError

#: ``target param -> source``. Sources: ``"user"``, ``"scope"``, ``"ctx"`` or a
#: field name carried by the link.
USER = "user"
SCOPE = "scope"
CTX = "ctx"

DEFAULT_TTL_SECONDS = 300
DEFAULT_WAIT_SECONDS = 300
DEFAULT_POLL_INTERVAL = 1.0


@dataclass(frozen=True)
class UsageEntry:
    """A registered use of a one-time link.

    Says how long a link lives, which action to forward to after verification,
    how to map identity into that action's parameters, and whether the redeemer
    must be the same subject the link was issued for.
    """

    purpose: str
    ttl_seconds: int = DEFAULT_TTL_SECONDS
    target: str = ""
    param_mapping: Mapping[str, str] = field(default_factory=dict)
    subject_binding: bool = False

    def __post_init__(self) -> None:
        if not self.purpose:
            raise ValueError("usage purpose is required")
        if self.ttl_seconds <= 0:
            raise ValueError("usage ttl_seconds must be positive")


@dataclass(frozen=True)
class DelegatedLink:
    """What ``issue`` returns: an opaque uuid, its URL and expiry.

    Deliberately carries no private fields: this is what may cross the MCP
    channel.
    """

    uuid: str
    url: str
    expires_at: datetime


@dataclass(frozen=True)
class Delegation:
    """Result of ``check``/``redeem``: the validated link plus forwarding data."""

    uuid: str
    purpose: str
    fields: Mapping[str, Any]
    subject: str | None = None
    usage: UsageEntry | None = None
    expires_at: datetime | None = None


@dataclass(frozen=True)
class DelegationResult:
    """Outcome of ``wait_for``, shaped so an agent knows what to do next."""

    status: str  # completed | timeout | expired | invalid
    data: Any = None


class LinkForwarder(Protocol):
    """Dispatch the redeemed link into the target action through its Surface."""

    def forward(self, target: str, ctx: Any, params: Mapping[str, Any]) -> Any: ...


class AsyncLinkForwarder(Protocol):
    """Async counterpart; same method name."""

    async def forward(self, target: str, ctx: Any, params: Mapping[str, Any]) -> Any: ...


class DelegatedIssueInput:
    """Input of the issue endpoint: a registered purpose plus link fields.

    Extra fields are carried into the link record, never echoed back over the
    MCP channel (the response is only uuid/url/expires_at).
    """

    def __init__(self, purpose: str, fields: Mapping[str, Any]) -> None:
        self.purpose = purpose
        self.fields = dict(fields)

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedIssueInput:
        purpose = raw.get("purpose")
        if not purpose:
            raise ValidationError("purpose is required", details={"field": "purpose"})
        fields = {key: value for key, value in raw.items() if key != "purpose"}
        return cls(str(purpose), fields)

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["purpose"],
            "properties": {"purpose": {"type": "string"}},
            "additionalProperties": True,
        }


class DelegatedStateInput:
    """Input of the state endpoint: the link uuid."""

    def __init__(self, token: str) -> None:
        self.token = token

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedStateInput:
        token = raw.get("token")
        if not token:
            raise ValidationError("token is required", details={"field": "token"})
        return cls(str(token))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["token"],
            "properties": {"token": {"type": "string"}},
        }


class DelegatedWaitInput:
    """Input of the wait tool: the link uuid plus a bounded timeout."""

    def __init__(self, token: str, timeout: float = DEFAULT_WAIT_SECONDS) -> None:
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedWaitInput:
        token = raw.get("token")
        if not token:
            raise ValidationError("token is required", details={"field": "token"})
        raw_timeout = raw.get("timeout")
        if raw_timeout is None:
            return cls(str(token))
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "timeout must be a number of seconds", details={"field": "timeout"}
            ) from exc
        if not math.isfinite(timeout) or timeout < 0:
            raise ValidationError(
                "timeout must be a non-negative number of seconds",
                details={"field": "timeout"},
            )
        return cls(str(token), timeout)

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["token"],
            "properties": {
                "token": {"type": "string", "description": "delegated link uuid"},
                "timeout": {
                    "type": "number",
                    "minimum": 0,
                    "default": DEFAULT_WAIT_SECONDS,
                    "description": "maximum seconds to wait for redemption",
                },
            },
        }


def map_params(
    usage: UsageEntry,
    delegation: Delegation,
    ctx: Any,
) -> dict[str, Any]:
    """Map authenticated identity and link fields into target parameters."""
    identity = getattr(ctx, "identity", None)
    subject = delegation.subject or (identity.subject if identity is not None else None)
    scopes = identity.scopes if identity is not None else frozenset()
    kwargs: dict[str, Any] = {}
    for target_name, source in usage.param_mapping.items():
        if source == USER:
            kwargs[target_name] = subject
        elif source == SCOPE:
            kwargs[target_name] = scopes
        elif source == CTX:
            kwargs[target_name] = ctx
        elif source in delegation.fields:
            kwargs[target_name] = delegation.fields[source]
    return kwargs
