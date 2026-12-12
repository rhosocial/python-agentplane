# src/rhosocial/agentplane/features/async_/logging.py

"""Async logging Feature: observe the final Outcome, never the raw credential."""

from __future__ import annotations

import logging
from typing import Any

from ...context import ActionContext, Outcome
from ..base import LoggingConfig, log_fields

logger = logging.getLogger("rhosocial.agentplane")


class AsyncLoggingFeature:
    def __init__(self, config: LoggingConfig | None = None) -> None:
        self.config = config or LoggingConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        return await action(ctx)

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        logger.info("action", extra=log_fields(self.config, ctx, outcome))
