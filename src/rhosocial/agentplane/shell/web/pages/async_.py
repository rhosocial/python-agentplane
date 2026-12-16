# src/rhosocial/agentplane/shell/web/pages/async_.py

"""Async delegated confirmation pages. Never imports ``pages/sync.py``.

The browser flow is two audited steps behind one submission: POST decides, and
(by default) the approved grant is executed immediately afterwards. A deny is
terminal and renders the decided page. The execution count, grant window and
parameter equality are the store's rules, not this module's.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from ....context import ActionContext
from ....errors import AgentplaneError, ReauthenticationRequired
from ....security.csrf.base import CsrfConfig, check, cookie_header
from ....security.delegated.base import (
    DECISION_APPROVE,
    ERROR_MESSAGE_LIMIT,
    STATE_APPROVED,
    STATE_DENIED,
    AsyncLinkForwarder,
    Delegation,
    map_params,
)
from ....security.delegated.store.async_ import AsyncDelegatedLinkStore
from ...rest.errors import status_for
from ..base import Page, environment, pretty, render_page

INVALID_STATUS = 410

#: Optional stronger-authentication hook run before a decision and execution.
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

    # --- POST: decide ------------------------------------------------------

    async def decide(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
        locale: str = "en",
    ) -> Page:
        """Record the decision, then execute an approval when configured to."""
        environment = self._environment_for(locale)
        refusal = await self._refuse(environment, form, csrf_cookie, ctx, locale)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        delegation = await self.store.check(token, subject=_subject(context))
        if delegation is None or delegation.usage is None:
            return self._invalid(locale)
        decision = str(form.get("decision") or DECISION_APPROVE)
        params = map_params(delegation.usage, delegation, context)
        try:
            outcome = await self.store.decide(
                token,
                decision=decision,
                subject=_subject(context),
                params=params,
            )
        except AgentplaneError as exc:
            return self._error(environment, exc, locale)
        if outcome is None:
            return self._invalid(locale)
        if outcome.state == STATE_DENIED:
            return self._decided(environment, delegation.purpose, "denied", locale)
        if not self.execute_on_approve:
            return self._decided(environment, delegation.purpose, "approved", locale)
        return await self._execute(
            token,
            usage=delegation.usage,
            context=context,
            environment=environment,
            locale=locale,
        )

    # --- POST: execute -----------------------------------------------------

    async def execute(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
        locale: str = "en",
    ) -> Page:
        """Execute an already approved grant (the separate-submission flow)."""
        environment = self._environment_for(locale)
        refusal = await self._refuse(environment, form, csrf_cookie, ctx, locale)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        status = await self.store.status(token, requester=None)
        if status is None:
            return self._invalid(locale)
        usage = await self.store.get_usage(status.purpose)
        if usage is None:
            return self._invalid(locale)
        return await self._execute(
            token,
            usage=usage,
            context=context,
            environment=environment,
            locale=locale,
        )

    # --- GET: result -------------------------------------------------------

    async def result(
        self,
        token: str,
        *,
        ctx: ActionContext | None = None,
        locale: str = "en",
    ) -> Page:
        """Read a payload result once; a second read is a 410."""
        environment = self._environment_for(locale)
        context = self._context(ctx)
        payload = await self.store.view_result(token, subject=_subject(context))
        if payload is None:
            return self._invalid(locale)
        return render_page(
            environment,
            "delegated_result.html",
            result=pretty(payload),
            locale=locale,
        )

    # --- internals ---------------------------------------------------------

    async def _execute(
        self,
        token: str,
        *,
        usage: Any,
        context: ActionContext,
        environment: Any,
        locale: str,
    ) -> Page:
        status = await self.store.status(token)
        if status is None or status.state != STATE_APPROVED:
            return self._invalid(locale)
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
            outcome = await self.store.execute(
                token, subject=_subject(context), params=params
            )
        except AgentplaneError as exc:
            return self._error(environment, exc, locale)
        if outcome is None:
            return self._invalid(locale)
        try:
            result = await self.forwarder.forward(usage.target, context, params)
        except AgentplaneError as exc:
            # The server owns the explanation: the same code and message the
            # confirmation page shows are what a polling caller sees later.
            await self.store.finish(
                token,
                ok=False,
                error_code=str(exc.code),
                error_message=str(exc)[:ERROR_MESSAGE_LIMIT],
            )
            return self._error(environment, exc, locale)
        await self.store.finish(token, ok=True, result=result)
        return render_page(
            environment,
            "delegated_done.html",
            purpose=status.purpose,
            result=pretty(result),
            locale=locale,
        )

    async def _refuse(
        self,
        environment: Any,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None,
        locale: str,
    ) -> Page | None:
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return render_page(
                environment,
                "delegated_forbidden.html",
                status=403,
                message="CSRF token missing or mismatched.",
                locale=locale,
            )
        if self.step_up is not None:
            try:
                await self.step_up(self._context(ctx))
            except ReauthenticationRequired:
                raise
            except AgentplaneError as exc:
                return self._error(environment, exc, locale)
        return None

    def _context(self, ctx: ActionContext | None) -> ActionContext:
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        return context

    def _decided(self, environment: Any, purpose: str, decision: str, locale: str) -> Page:
        return render_page(
            environment,
            "delegated_decided.html",
            purpose=purpose,
            decision=decision,
            locale=locale,
        )

    def _error(self, environment: Any, exc: AgentplaneError, locale: str) -> Page:
        return render_page(
            environment,
            "delegated_forbidden.html",
            status=status_for(exc),
            message=str(exc),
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
