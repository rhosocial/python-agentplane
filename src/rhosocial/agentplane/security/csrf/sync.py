# src/rhosocial/agentplane/security/csrf/sync.py

"""Sync CSRF Feature. Never imports ``security/csrf/async_.py``."""

from __future__ import annotations

from typing import Any

from ...context import ActionContext, Outcome
from ...errors import PermissionDenied
from .base import CsrfConfig, check


class CsrfFeature:
    """Check the double-submit pair on write methods of a web Surface."""

    def __init__(self, config: CsrfConfig | None = None) -> None:
        self.config = config or CsrfConfig()

    def wrap(self, action: Any, ctx: ActionContext) -> Any:
        self._check(ctx)
        return action(ctx)

    def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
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
