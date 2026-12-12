# src/rhosocial/agentplane/features/async_/audit.py

"""Async audit Feature: observe who ran what and whether it succeeded."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ..base import AuditConfig


class AsyncAuditFeature:
    def __init__(self, config: AuditConfig | None = None) -> None:
        self.config = config or AuditConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        return await action(ctx)

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        sink = self.config.sink
        if sink is None:
            return
        sink(outcome.action_id, outcome.subject, outcome.trace_id, outcome.ok, outcome.code)
