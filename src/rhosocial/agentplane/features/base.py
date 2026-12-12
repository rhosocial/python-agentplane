# src/rhosocial/agentplane/features/base.py

"""Track-neutral Feature configs and pure helpers.

No I/O, no await, no protocol imports. Sync and async Feature classes import
this module; they never import each other.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from ..context import ActionContext, Outcome
from ..security.base import RateLimit


@dataclass(frozen=True)
class AccessConfig:
    """How access is evaluated; the endpoint's ActionSpec supplies scopes."""

    #: Extraction strategy: bearer | hmac | none. Implemented by the adapter.
    credential: str = "bearer"
    #: Track-specific resolver: sync PrincipalResolver or AsyncPrincipalResolver.
    resolver: Any = None
    #: Track-specific limiter: sync RateLimiter or AsyncRateLimiter.
    limiter: Any = None
    #: Verify a callback credential (webhook HMAC etc.). The object exposes
    #: ``verify(*, payload, signature, headers) -> Principal | None``; the async
    #: track awaits it. The framework never knows the signing scheme.
    hmac_verifier: Any = None
    #: Apply a coarse client-key limit before resolving identity (DoS guard).
    rate_before_identity: bool = False
    #: Rate applied to anonymous callers / pre-identity checks.
    default_rate: RateLimit | None = None
    #: Development-only fallback identity, used only when no credential is
    #: presented at all. It is never a substitute for a bad credential, and the
    #: scope checks still run against it. Production leaves it ``None``.
    anonymous_principal: Any = None


@dataclass(frozen=True)
class LoggingConfig:
    include_input: bool = True
    max_input_chars: int = 200


@dataclass(frozen=True)
class TracingConfig:
    generate_if_missing: bool = True


#: (action_id, subject, trace_id, ok, code) -> None
AuditSink = Callable[[str, str, str, bool, str], None]


@dataclass(frozen=True)
class AuditConfig:
    sink: AuditSink | None = None


def ensure_trace_id(config: TracingConfig, ctx: ActionContext) -> None:
    if not ctx.trace_id and config.generate_if_missing:
        ctx.trace_id = uuid.uuid4().hex


def log_fields(config: LoggingConfig, ctx: ActionContext, outcome: Outcome) -> dict[str, Any]:
    """Build the structured log payload; never includes the raw credential."""
    http = ctx.transport.get("http", {}) if isinstance(ctx.transport, dict) else {}
    fields: dict[str, Any] = {
        "trace_id": ctx.trace_id,
        "action": ctx.action.id if ctx.action else "",
        "track": ctx.action.track if ctx.action else "",
        "subject": outcome.subject,
        "ok": outcome.ok,
        "code": outcome.code,
        "transport": ctx.transport.get("name", ""),
        "http_method": http.get("method", ""),
        "http_path": http.get("path", ""),
    }
    if config.include_input and ctx.input is not None:
        text = str(ctx.input)
        fields["input"] = (
            text[: config.max_input_chars] + "…" if len(text) > config.max_input_chars else text
        )
    return fields
