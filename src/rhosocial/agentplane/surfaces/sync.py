# src/rhosocial/agentplane/surfaces/sync.py

"""Sync Surface/Feature pipeline. Never imports ``surfaces/async_.py``.

Feature order is outermost-first: ``features[0]`` enters first and exits last.
Features implement ``wrap`` (admission/wrapping) and ``observe`` (post-result
observation). ``observe`` runs after the action and after any exception, which
is what lets logging/audit see the final outcome instead of guessing it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from ..context import ActionContext, Outcome, outcome_from
from ..features.base import AccessConfig, AuditConfig, LoggingConfig, TracingConfig
from ..features.sync import AccessFeature, AuditFeature, LoggingFeature, TracingFeature
from ..views import V

logger = logging.getLogger("rhosocial.agentplane")

Action = Callable[[ActionContext], V]


class Feature(Protocol):
    """A sync cross-cutting feature."""

    def wrap(self, action: Action, ctx: ActionContext) -> V: ...

    def observe(self, ctx: ActionContext, outcome: Outcome) -> None: ...


def _bind(wrapper: Callable[[Action, ActionContext], V], wrapped: Action) -> Action:
    def bound(ctx: ActionContext) -> V:
        return wrapper(wrapped, ctx)

    return bound


def _observe_all(features: tuple[Feature, ...], ctx: ActionContext, outcome: Outcome) -> None:
    for feature in features:
        try:
            feature.observe(ctx, outcome)
        except Exception:  # noqa: BLE001 - observability must not mask the business error
            logger.exception("feature.observe failed for action %r", ctx.action)


@dataclass(frozen=True)
class Surface:
    """A named, ordered bundle of sync Features."""

    name: str
    features: tuple[Feature, ...] = ()

    def invoke(self, action: Action, ctx: ActionContext) -> V:
        pipeline = action
        for feature in reversed(self.features):
            pipeline = _bind(feature.wrap, pipeline)
        try:
            result = pipeline(ctx)
        except Exception as exc:
            _observe_all(self.features, ctx, outcome_from(ctx, exc))
            raise
        _observe_all(self.features, ctx, outcome_from(ctx))
        return result


def rest_surface(
    *,
    access: AccessConfig | None = None,
    logging: LoggingConfig | None = None,
    tracing: TracingConfig | None = None,
    audit: AuditConfig | None = None,
    name: str = "rest",
) -> Surface:
    """REST admission surface: tracing -> logging -> audit -> access."""
    features: list[Feature] = []
    if tracing is not None:
        features.append(TracingFeature(tracing))
    if logging is not None:
        features.append(LoggingFeature(logging))
    if audit is not None:
        features.append(AuditFeature(audit))
    if access is not None:
        features.append(AccessFeature(access))
    return Surface(name=name, features=tuple(features))


def command_surface(
    *,
    logging: LoggingConfig | None = None,
    audit: AuditConfig | None = None,
    name: str = "command",
) -> Surface:
    """CLI surface: logging/audit only."""
    features: list[Feature] = []
    if logging is not None:
        features.append(LoggingFeature(logging))
    if audit is not None:
        features.append(AuditFeature(audit))
    return Surface(name=name, features=tuple(features))


def webhook_surface(
    *,
    access: AccessConfig,
    logging: LoggingConfig | None = None,
    audit: AuditConfig | None = None,
    name: str = "webhook",
) -> Surface:
    """Webhook is a REST variant; signature checks belong to the adapter."""
    return rest_surface(access=access, logging=logging, audit=audit, name=name)


def bare_surface(name: str = "base") -> Surface:
    """No features attached."""
    return Surface(name=name)
