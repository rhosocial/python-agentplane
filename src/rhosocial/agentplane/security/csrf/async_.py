# src/rhosocial/agentplane/security/csrf/async_.py

"""Async CSRF Feature. Never imports ``security/csrf/sync.py``."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ...errors import PermissionDenied
from .base import CsrfConfig, check


class AsyncCsrfFeature:
    """Async counterpart of ``CsrfFeature``; same method names."""

    def __init__(self, config: CsrfConfig | None = None) -> None:
        self.config = config or CsrfConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        self._check(ctx)
        return await action(ctx)

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None

    def _check(self, ctx: ActionContext) -> None:
        http = ctx.transport.get("http", {})
        csrf = http.get("csrf", {}) if isinstance(http, dict) else {}
        if not check(
            self.config,
            method=str(http.get("method", "")),
            cookie=csrf.get("cookie"),
            header=csrf.get("header"),
            form=csrf.get("form"),
        ):
            raise PermissionDenied(
                "CSRF token missing or mismatched",
                details={"code": "csrf_failed"},
            )
