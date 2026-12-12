# src/rhosocial/agentplane/surfaces/async_.py

"""Async Surface/Feature pipeline. Never imports ``surfaces/sync.py``.

Same contract as the sync module: outermost-first order, ``wrap`` for
admission/wrapping, ``await observe`` after the result (success or exception).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from ..context import ActionContext, Outcome, outcome_from
from ..features.async_ import (
    AsyncAccessFeature,
    AsyncAuditFeature,
    AsyncLoggingFeature,
    AsyncTracingFeature,
)
from ..features.base import AccessConfig, AuditConfig, LoggingConfig, TracingConfig
from ..views import V

logger = logging.getLogger("rhosocial.agentplane")

AsyncAction = Callable[[ActionContext], Awaitable[V]]


class AsyncFeature(Protocol):
    """An async cross-cutting feature."""

    async def wrap(self, action: AsyncAction, ctx: ActionContext) -> V: ...

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None: ...


def _bind(
    wrapper: Callable[[AsyncAction, ActionContext], Awaitable[V]],
    wrapped: AsyncAction,
) -> AsyncAction:
    async def bound(ctx: ActionContext) -> V:
        return await wrapper(wrapped, ctx)

    return bound


async def _observe_all(
    features: tuple[AsyncFeature, ...], ctx: ActionContext, outcome: Outcome
) -> None:
    for feature in features:
        try:
            await feature.observe(ctx, outcome)
        except Exception:  # noqa: BLE001 - observability must not mask the business error
            logger.exception("feature.observe failed for action %r", ctx.action)


@dataclass(frozen=True)
class AsyncSurface:
    """A named, ordered bundle of async Features."""

    name: str
    features: tuple[AsyncFeature, ...] = ()

    async def invoke(self, action: AsyncAction, ctx: ActionContext) -> V:
        pipeline = action
        for feature in reversed(self.features):
            pipeline = _bind(feature.wrap, pipeline)
        try:
            result = await pipeline(ctx)
        except Exception as exc:
            await _observe_all(self.features, ctx, outcome_from(ctx, exc))
            raise
        await _observe_all(self.features, ctx, outcome_from(ctx))
        return result


def arest_surface(
    *,
    access: AccessConfig | None = None,
    logging: LoggingConfig | None = None,
    tracing: TracingConfig | None = None,
    audit: AuditConfig | None = None,
    name: str = "rest",
) -> AsyncSurface:
    """Async REST admission surface: tracing -> logging -> audit -> access."""
    features: list[AsyncFeature] = []
    if tracing is not None:
        features.append(AsyncTracingFeature(tracing))
    if logging is not None:
        features.append(AsyncLoggingFeature(logging))
    if audit is not None:
        features.append(AsyncAuditFeature(audit))
    if access is not None:
        features.append(AsyncAccessFeature(access))
    return AsyncSurface(name=name, features=tuple(features))


def acommand_surface(
    *,
    logging: LoggingConfig | None = None,
    audit: AuditConfig | None = None,
    name: str = "command",
) -> AsyncSurface:
    """Async CLI surface: logging/audit only."""
    features: list[AsyncFeature] = []
    if logging is not None:
        features.append(AsyncLoggingFeature(logging))
    if audit is not None:
        features.append(AsyncAuditFeature(audit))
    return AsyncSurface(name=name, features=tuple(features))


def abare_surface(name: str = "base") -> AsyncSurface:
    """No features attached."""
    return AsyncSurface(name=name)
