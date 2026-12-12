# src/rhosocial/agentplane/features/async_/tracing.py

"""Async tracing Feature: ensure every action has a trace id."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ..base import TracingConfig, ensure_trace_id


class AsyncTracingFeature:
    def __init__(self, config: TracingConfig | None = None) -> None:
        self.config = config or TracingConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        ensure_trace_id(self.config, ctx)
        return await action(ctx)

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None
