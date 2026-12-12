# src/rhosocial/agentplane/features/sync/tracing.py

"""Sync tracing Feature: ensure every action has a trace id."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ..base import TracingConfig, ensure_trace_id


class TracingFeature:
    def __init__(self, config: TracingConfig | None = None) -> None:
        self.config = config or TracingConfig()

    def wrap(self, action: Any, ctx: ActionContext) -> Any:
        ensure_trace_id(self.config, ctx)
        return action(ctx)

    def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None
