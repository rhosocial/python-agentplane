# src/rhosocial/agentplane/context.py

"""ActionContext and Outcome: protocol-neutral per-request state.

Contains no HTTP types and no handles to a Service's private models. Adapters
build it from protocol input; Features and Actions read from it.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from .actions import ActionSpec
from .errors import AgentplaneError, PermissionDenied
from .security.base import Principal


@dataclass
class ActionContext:
    """The only carrier of per-request state."""

    action: ActionSpec | None = None
    identity: Principal | None = None
    #: Raw credential extracted by the adapter. AccessFeature clears it after
    #: resolving so Actions and logs never see the secret.
    credential: str | None = None
    input: Any = None
    trace_id: str = ""
    #: Request-scoped handles (e.g. a DB ConnectionSource); released by the App.
    resources: dict[str, Any] = field(default_factory=dict)
    #: Protocol facts, e.g. ``transport["http"] = {"method": ..., "status": ...}``.
    transport: dict[str, Any] = field(default_factory=dict)
    #: Framework-internal channel between Features. Actions should not use it.
    metadata: dict[str, Any] = field(default_factory=dict)

    def bind_action(self, spec: ActionSpec) -> None:
        """Attach the resolved spec before invoking its Action."""
        self.action = spec

    def require_identity(self) -> Principal:
        if self.identity is None:
            raise PermissionDenied("no authenticated identity")
        return self.identity

    def require_scope(self, scope: str) -> None:
        if self.identity is None or not self.identity.has_scope(scope):
            raise PermissionDenied(f"missing scope: {scope}")


@dataclass(frozen=True)
class Outcome:
    """The observable result of one action invocation."""

    ok: bool
    code: str = "ok"
    action_id: str = ""
    subject: str = "anonymous"
    trace_id: str = ""
    retry_after: float | None = None


def outcome_from(
    ctx: ActionContext,
    exc: BaseException | None = None,
    *,
    code: str = "ok",
) -> Outcome:
    """Build an Outcome from the context plus an optional exception."""
    if exc is None:
        return Outcome(
            ok=True,
            code=code,
            action_id=ctx.action.id if ctx.action else "",
            subject=ctx.identity.subject if ctx.identity else "anonymous",
            trace_id=ctx.trace_id,
        )
    if isinstance(exc, AgentplaneError):
        return Outcome(
            ok=False,
            code=exc.code,
            action_id=ctx.action.id if ctx.action else "",
            subject=ctx.identity.subject if ctx.identity else "anonymous",
            trace_id=ctx.trace_id,
            retry_after=exc.retry_after,
        )
    return Outcome(
        ok=False,
        code="internal_error",
        action_id=ctx.action.id if ctx.action else "",
        subject=ctx.identity.subject if ctx.identity else "anonymous",
        trace_id=ctx.trace_id,
    )
