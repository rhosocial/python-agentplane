# src/rhosocial/agentplane/shell/web/pages/sync.py

"""Sync delegated confirmation pages. Never imports ``pages/async_.py``.

The browser flow is two audited steps behind one submission: POST decides, and
(by default) the approved grant is executed immediately afterwards. A deny is
terminal and renders the decided page. Grant window, execution count and
parameter equality are the store's rules, not this module's.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from ....context import ActionContext
from ....errors import AgentplaneError, ReauthenticationRequired
from ....security.csrf.base import CsrfConfig, check, cookie_header
from ....security.delegated.base import (
    DECISION_APPROVE,
    ERROR_MESSAGE_LIMIT,
    STATE_APPROVED,
    STATE_DENIED,
    Delegation,
    LinkForwarder,
    map_params,
)
from ....security.delegated.store.sync import DelegatedLinkStore
from ...rest.errors import status_for
from ..base import Page, environment, pretty, render_page

INVALID_STATUS = 410

#: Optional stronger-authentication hook run before a decision and execution.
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
        execute_on_approve: bool = True,
    ) -> None:
        self.store = store
        self.forwarder = forwarder
        self.csrf = csrf or CsrfConfig()
        self.url_prefix = url_prefix.rstrip("/")
        self.step_up = step_up
        self.execute_on_approve = execute_on_approve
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

    # --- POST: decide ------------------------------------------------------

    def decide(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
    ) -> Page:
        """Record the decision, then execute an approval when configured to."""
        refusal = self._refuse(form, csrf_cookie, ctx)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        delegation = self.store.check(token, subject=_subject(context))
        if delegation is None or delegation.usage is None:
            return self._invalid()
        decision = str(form.get("decision") or DECISION_APPROVE)
        params = map_params(delegation.usage, delegation, context)
        try:
            outcome = self.store.decide(
                token,
                decision=decision,
                subject=_subject(context),
                params=params,
            )
        except AgentplaneError as exc:
            return self._error(exc)
        if outcome is None:
            return self._invalid()
        if outcome.state == STATE_DENIED:
            return self._decided(delegation.purpose, "denied")
        if not self.execute_on_approve:
            return self._decided(delegation.purpose, "approved")
        return self._execute(token, usage=delegation.usage, context=context)

    # --- POST: execute -----------------------------------------------------

    def execute(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
    ) -> Page:
        """Execute an already approved grant (the separate-submission flow)."""
        refusal = self._refuse(form, csrf_cookie, ctx)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        status = self.store.status(token, requester=None)
        if status is None:
            return self._invalid()
        usage = self.store.get_usage(status.purpose)
        if usage is None:
            return self._invalid()
        return self._execute(token, usage=usage, context=context)

    # --- GET: result -------------------------------------------------------

    def result(self, token: str, *, ctx: ActionContext | None = None) -> Page:
        """Read a payload result once; a second read is a 410."""
        context = self._context(ctx)
        payload = self.store.view_result(token, subject=_subject(context))
        if payload is None:
            return self._invalid()
        return render_page(
            self._env,
            "delegated_result.html",
            result=pretty(payload),
        )

    # --- internals ---------------------------------------------------------

    def _execute(self, token: str, *, usage: Any, context: ActionContext) -> Page:
        status = self.store.status(token)
        if status is None or status.state != STATE_APPROVED:
            return self._invalid()
        delegation = Delegation(
            uuid=token,
            purpose=status.purpose,
            subject=status.subject,
            fields=dict(status.fields),
            usage=usage,
            expires_at=status.link_expires_at,
        )
        params = map_params(usage, delegation, context)
        try:
            outcome = self.store.execute(
                token, subject=_subject(context), params=params
            )
        except AgentplaneError as exc:
            return self._error(exc)
        if outcome is None:
            return self._invalid()
        try:
            result = self.forwarder.forward(usage.target, context, params)
        except AgentplaneError as exc:
            # The server owns the explanation; the page and a later poll see
            # the same code and message.
            self.store.finish(
                token,
                ok=False,
                error_code=str(exc.code),
                error_message=str(exc)[:ERROR_MESSAGE_LIMIT],
            )
            return self._error(exc)
        self.store.finish(token, ok=True, result=result)
        return render_page(
            self._env,
            "delegated_done.html",
            purpose=status.purpose,
            result=pretty(result),
        )

    def _refuse(
        self,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None,
    ) -> Page | None:
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return render_page(
                self._env,
                "delegated_forbidden.html",
                status=403,
                message="CSRF token missing or mismatched.",
            )
        if self.step_up is not None:
            try:
                self.step_up(self._context(ctx))
            except ReauthenticationRequired:
                raise
            except AgentplaneError as exc:
                return self._error(exc)
        return None

    def _context(self, ctx: ActionContext | None) -> ActionContext:
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        return context

    def _decided(self, purpose: str, decision: str) -> Page:
        return render_page(
            self._env,
            "delegated_decided.html",
            purpose=purpose,
            decision=decision,
        )

    def _error(self, exc: AgentplaneError) -> Page:
        return render_page(
            self._env,
            "delegated_forbidden.html",
            status=status_for(exc),
            message=str(exc),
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
