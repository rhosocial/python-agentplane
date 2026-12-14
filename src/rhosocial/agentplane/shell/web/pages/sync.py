# src/rhosocial/agentplane/shell/web/pages/sync.py

"""Sync delegated confirmation pages. Never imports ``pages/async_.py``.

The browser flow is: GET the link (verify + render the form), POST it (CSRF
check, atomic redeem, forward through the target's Surface). A link is valid
until redeemed; after that both GET and POST answer 410.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ....context import ActionContext
from ....errors import AgentplaneError
from ....security.csrf.base import CsrfConfig, check, cookie_header
from ....security.delegated.base import LinkForwarder, map_params
from ....security.delegated.store.sync import DelegatedLinkStore
from ...rest.errors import status_for
from ..base import Page, environment, pretty, render_page

INVALID_STATUS = 410

#: Optional stronger-authentication hook run before redemption.
StepUp = Callable[[ActionContext], None]


class DelegatedPages:
    """Render and execute the delegated confirmation pages (sync)."""

    def __init__(
        self,
        store: DelegatedLinkStore,
        forwarder: LinkForwarder,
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

    def view(self, token: str, *, csrf_cookie: str | None = None) -> Page:
        delegation = self.store.check(token)
        if delegation is None:
            return self._invalid()
        csrf_token = csrf_cookie or self.csrf.issue()
        headers = {} if csrf_cookie else {"Set-Cookie": cookie_header(self.csrf, csrf_token)}
        return render_page(
            self._env,
            "delegated_view.html",
            headers=headers,
            purpose=delegation.purpose,
            expires_at=_expiry(delegation),
            fields=dict(delegation.fields),
            form_path=f"{self.url_prefix}/{token}",
            csrf_field=self.csrf.form_field,
            csrf_token=csrf_token,
        )

    # --- POST --------------------------------------------------------------

    def submit(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
    ) -> Page:
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return render_page(
                self._env,
                "delegated_forbidden.html",
                status=403,
                message="CSRF token missing or mismatched.",
            )
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        if self.step_up is not None:
            try:
                self.step_up(context)
            except AgentplaneError as exc:
                return render_page(
                    self._env,
                    "delegated_forbidden.html",
                    status=status_for(exc),
                    message=str(exc),
                )
        delegation = self.store.redeem(token, subject=_subject(context))
        if delegation is None or delegation.usage is None:
            return self._invalid()
        params = map_params(delegation.usage, delegation, context)
        result = self.forwarder.forward(delegation.usage.target, context, params)
        return render_page(
            self._env,
            "delegated_done.html",
            purpose=delegation.purpose,
            result=pretty(result),
        )

    def _invalid(self) -> Page:
        return render_page(
            self._env,
            "delegated_invalid.html",
            status=INVALID_STATUS,
            message="This link is invalid, expired or already used.",
        )


def _subject(ctx: ActionContext) -> str | None:
    return ctx.identity.subject if ctx.identity is not None else None


def _expiry(delegation: Any) -> str:
    expires = delegation.expires_at
    return expires.isoformat() if expires is not None else ""
