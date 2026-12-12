# src/rhosocial/agentplane/features/sync/audit.py

"""Sync audit Feature: observe who ran what and whether it succeeded."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ..base import AuditConfig


class AuditFeature:
    def __init__(self, config: AuditConfig | None = None) -> None:
        self.config = config or AuditConfig()

    def wrap(self, action: Any, ctx: ActionContext) -> Any:
        return action(ctx)

    def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        sink = self.config.sink
        if sink is None:
            return
        sink(outcome.action_id, outcome.subject, outcome.trace_id, outcome.ok, outcome.code)
