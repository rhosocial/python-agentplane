# src/rhosocial/agentplane/shell/web/pages/async_.py

"""Async delegated confirmation pages. Never imports ``pages/sync.py``.

Same browser flow as the sync track: GET verifies and renders, POST checks
CSRF, redeems atomically and forwards through the target's Surface.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from ....context import ActionContext
from ....errors import AgentplaneError
from ....security.csrf.base import CsrfConfig, check, cookie_header
from ....security.delegated.base import AsyncLinkForwarder, map_params
from ....security.delegated.store.async_ import AsyncDelegatedLinkStore
from ...rest.errors import status_for
from ..base import Page, environment, pretty, render_page

INVALID_STATUS = 410

#: Optional stronger-authentication hook run before redemption.
StepUp = Callable[[ActionContext], Awaitable[None]]


class AsyncDelegatedPages:
    """Render and execute the delegated confirmation pages (async)."""

    def __init__(
        self,
        store: AsyncDelegatedLinkStore,
        forwarder: AsyncLinkForwarder,
        *,
        csrf: CsrfConfig | None = None,
        url_prefix: str = "/auth/delegated",
        step_up: StepUp | None = None,
    ) -> None:
        self.store = store
        self.forwarder = forwarder
        self.csrf = csrf or CsrfConfig()
        self.url_prefix = url_prefix.rstrip("/")
        self.step_up = step_up
        self._env = environment()

    # --- GET ---------------------------------------------------------------

    def _environment_for(self, locale: str) -> Any:
        """The template environment for one locale (applications may override)."""
        return self._env

    async def view(
        self, token: str, *, csrf_cookie: str | None = None, locale: str = "en"
    ) -> Page:
        environment = self._environment_for(locale)
        delegation = await self.store.check(token)
        if delegation is None:
            return self._invalid(locale)
        csrf_token = csrf_cookie or self.csrf.issue()
        headers = {} if csrf_cookie else {"Set-Cookie": cookie_header(self.csrf, csrf_token)}
        reasons = delegation.reasons
        return render_page(
            environment,
            "delegated_view.html",
            headers=headers,
            purpose=delegation.purpose,
            expires_at=_expiry(delegation),
            fields=dict(delegation.fields),
            reason_labels=reasons.label(locale) if reasons is not None else (),
            form_path=f"{self.url_prefix}/{token}",
            csrf_field=self.csrf.form_field,
            csrf_token=csrf_token,
            locale=locale,
        )

    # --- POST --------------------------------------------------------------

    async def submit(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
        locale: str = "en",
    ) -> Page:
        environment = self._environment_for(locale)
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return render_page(
                environment,
                "delegated_forbidden.html",
                status=403,
                message="CSRF token missing or mismatched.",
                locale=locale,
            )
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        if self.step_up is not None:
            try:
                await self.step_up(context)
            except AgentplaneError as exc:
                return render_page(
                    environment,
                    "delegated_forbidden.html",
                    status=status_for(exc),
                    message=str(exc),
                    locale=locale,
                )
        delegation = await self.store.redeem(token, subject=_subject(context))
        if delegation is None or delegation.usage is None:
            return self._invalid(locale)
        params = map_params(delegation.usage, delegation, context)
        result = await self.forwarder.forward(delegation.usage.target, context, params)
        return render_page(
            environment,
            "delegated_done.html",
            purpose=delegation.purpose,
            result=pretty(result),
            locale=locale,
        )

    def _invalid(self, locale: str = "en") -> Page:
        return render_page(
            self._environment_for(locale),
            "delegated_invalid.html",
            status=INVALID_STATUS,
            message="This link is invalid, expired or already used.",
            locale=locale,
        )


def _subject(ctx: ActionContext) -> str | None:
    return ctx.identity.subject if ctx.identity is not None else None


def _expiry(delegation: Any) -> str:
    expires = delegation.expires_at
    return expires.isoformat() if expires is not None else ""
