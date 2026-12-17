# src/rhosocial/agentplane/shell/web/pages/async_.py

"""Async delegated confirmation pages. Never imports ``pages/sync.py``.

The browser flow is two audited steps behind one submission: POST decides, and
(by default) the approved grant is executed immediately afterwards. A deny is
terminal and renders the decided page. The execution count, grant window and
parameter equality are the store's rules, not this module's.

The page is one page. A submission may be answered as HTML (the no-JS
fallback) or as the JSON document an in-place ``fetch`` reads; either way a
second submission of an already redeemed link reports the state it reached
instead of a 410, because the redemption already happened and navigation must
not turn a success into "this link has expired".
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
    MODE_SESSION_WINDOW,
    RESULT_DECISION,
    RESULT_NONE,
    STATE_APPROVED,
    STATE_DENIED,
    STATE_PENDING,
    USE_COMPLETED,
    USE_EXHAUSTED,
    USE_EXPIRED,
    USE_FAILED,
    USE_REVOKED,
    USE_SUBJECT_MISMATCH,
    AsyncLinkForwarder,
    Delegation,
    LinkStatus,
    UseClaim,
    map_params,
    params_digest,
)
from ....security.delegated.store.async_ import AsyncDelegatedLinkStore
from ...rest.errors import status_for
from .. import delegated_json as contract
from ..base import Page, environment, json_page, pretty, render_page

INVALID_STATUS = 410

#: The message a link that is unknown, expired or already used answers with.
INVALID_MESSAGE = "This link is invalid, expired or already used."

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

    async def view(self, token: str, *, csrf_cookie: str | None = None, locale: str = "en") -> Page:
        environment = self._environment_for(locale)
        delegation = await self.store.check(token)
        if delegation is None:
            return self._invalid(locale)
        if delegation.usage is not None and delegation.usage.mode == MODE_SESSION_WINDOW:
            return self._window_view(
                token,
                delegation,
                csrf_cookie=csrf_cookie,
                locale=locale,
            )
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

    def _window_view(
        self,
        token: str,
        delegation: Delegation,
        *,
        csrf_cookie: str | None,
        locale: str,
    ) -> Page:
        """The reusable page: no approve/deny, a form that stays usable."""
        environment = self._environment_for(locale)
        csrf_token = csrf_cookie or self.csrf.issue()
        headers = {} if csrf_cookie else {"Set-Cookie": cookie_header(self.csrf, csrf_token)}
        remaining = (
            None if delegation.max_uses is None else max(0, delegation.max_uses - delegation.uses)
        )
        return render_page(
            environment,
            "delegated_window.html",
            headers=headers,
            purpose=delegation.purpose,
            expires_at=_expiry(delegation),
            fields=dict(delegation.fields),
            form_path=f"{self.url_prefix}/{token}",
            csrf_field=self.csrf.form_field,
            csrf_token=csrf_token,
            locale=locale,
            remaining=remaining,
            uses=delegation.uses,
            max_uses=delegation.max_uses,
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
        json_mode: bool = False,
    ) -> Page:
        """Record the decision, then execute an approval when configured to.

        ``json_mode`` selects the answer's media type only; the sequence, the
        store's transitions and the audit trail are identical on both paths.
        """
        environment = self._environment_for(locale)
        refusal = await self._refuse(
            environment, form, csrf_cookie, ctx, locale, json_mode=json_mode
        )
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        snapshot = await self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(locale, json_mode=json_mode)
        status, usage = snapshot
        if usage is not None and usage.mode == MODE_SESSION_WINDOW:
            return await self._use_window(
                token,
                usage=usage,
                form=form,
                context=context,
                environment=environment,
                locale=locale,
                json_mode=json_mode,
            )
        if status.state == STATE_PENDING:
            delegation = await self.store.check(token, subject=_subject(context))
            if delegation is None or delegation.usage is None:
                return self._invalid(locale, json_mode=json_mode)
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
                return await self._after_refusal(
                    token, exc, environment, locale, json_mode=json_mode
                )
            if outcome is None:
                return self._invalid(locale, json_mode=json_mode)
            if outcome.state == STATE_DENIED:
                return self._decided(
                    environment,
                    delegation.purpose,
                    "denied",
                    decision=decision,
                    locale=locale,
                    json_mode=json_mode,
                )
            if not self.execute_on_approve:
                return self._decided(
                    environment,
                    delegation.purpose,
                    "approved",
                    decision=decision,
                    locale=locale,
                    json_mode=json_mode,
                )
            return await self._execute(
                token,
                usage=delegation.usage,
                context=context,
                environment=environment,
                purpose=delegation.purpose,
                locale=locale,
                json_mode=json_mode,
            )
        if status.state == STATE_APPROVED:
            # The decision was recorded by an earlier submission whose answer
            # was lost; re-deciding would be a second decision, so only the
            # guarded execution is repeated (the store caps it).
            if not self.execute_on_approve:
                return self._decided(
                    environment,
                    status.purpose,
                    "approved",
                    decision=status.decision,
                    locale=locale,
                    json_mode=json_mode,
                )
            return await self._execute(
                token,
                usage=usage,
                context=context,
                environment=environment,
                purpose=status.purpose,
                locale=locale,
                json_mode=json_mode,
            )
        # denied / completed / failed / expired / cancelled / executed: the
        # link already has an answer, and that answer is what a resubmit reads.
        return self._settled(status, locale=locale, json_mode=json_mode)

    # --- POST: execute -----------------------------------------------------

    async def execute(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
        locale: str = "en",
        json_mode: bool = False,
    ) -> Page:
        """Execute an already approved grant (the separate-submission flow)."""
        environment = self._environment_for(locale)
        refusal = await self._refuse(
            environment, form, csrf_cookie, ctx, locale, json_mode=json_mode
        )
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        snapshot = await self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(locale, json_mode=json_mode)
        status, usage = snapshot
        if status.state == STATE_PENDING:
            return self._terminal(
                state=contract.STATE_FAILED,
                purpose=status.purpose,
                decision=None,
                error_code="delegation.not_approved",
                error_message="This link has not been approved yet.",
                result=None,
                note="",
                locale=locale,
                json_mode=json_mode,
                http_status=409,
            )
        if status.state != STATE_APPROVED:
            return self._settled(status, locale=locale, json_mode=json_mode)
        return await self._execute(
            token,
            usage=usage,
            context=context,
            environment=environment,
            purpose=status.purpose,
            locale=locale,
            json_mode=json_mode,
        )

    # --- GET: result -------------------------------------------------------

    async def result(
        self,
        token: str,
        *,
        ctx: ActionContext | None = None,
        locale: str = "en",
        json_mode: bool = False,
    ) -> Page:
        """Read a payload result once; a second read explains, not 410.

        The payload itself stays one-time: the store hands it out exactly once.
        What changed is the second read's answer -- a consumed link is a known
        state, so it reports that state instead of pretending the link was
        never issued.
        """
        environment = self._environment_for(locale)
        context = self._context(ctx)
        payload = await self.store.view_result(token, subject=_subject(context))
        if payload is not None:
            if json_mode:
                return json_page(
                    contract.submission_payload(state=contract.STATE_COMPLETED, result=payload)
                )
            return render_page(
                environment,
                "delegated_result.html",
                result=pretty(payload),
                locale=locale,
            )
        snapshot = await self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(locale, json_mode=json_mode)
        status, _usage = snapshot
        if status.state == STATE_PENDING:
            return self._terminal(
                state=contract.STATE_FAILED,
                purpose=status.purpose,
                decision=None,
                error_code="delegation.pending",
                error_message="This link has not been decided yet.",
                result=None,
                note="",
                locale=locale,
                json_mode=json_mode,
                http_status=409,
            )
        return self._settled(
            status,
            locale=locale,
            json_mode=json_mode,
            note=_result_note(status),
        )

    # --- internals ---------------------------------------------------------

    async def _use_window(
        self,
        token: str,
        *,
        usage: Any,
        form: Mapping[str, str],
        context: ActionContext,
        environment: Any,
        locale: str,
        json_mode: bool,
    ) -> Page:
        """Run one use of a session-window link, then leave the page usable."""
        delegation = await self.store.check(token, subject=_subject(context))
        if delegation is None:
            return self._invalid(locale, json_mode=json_mode)
        params = map_params(usage, delegation, context)
        claim = await self.store.claim_use(
            token,
            subject=_subject(context) or "",
            action=str(usage.target),
            params_digest=params_digest(params),
        )
        if not claim.allowed:
            return self._window_refusal(
                token,
                delegation,
                claim,
                environment,
                locale,
                json_mode,
                csrf_token=str(form.get(self.csrf.form_field) or ""),
            )
        try:
            result = await self.forwarder.forward(str(usage.target), context, params)
        except AgentplaneError as exc:
            await self.store.record_use(
                token,
                claim.use_id or 0,
                state=USE_FAILED,
                error_code=str(exc.code),
                error_message=str(exc)[:ERROR_MESSAGE_LIMIT],
            )
            return self._window_page(
                token,
                delegation,
                environment,
                state="failed",
                message=str(exc),
                error_code=str(exc.code),
                result=None,
                remaining=claim.remaining,
                locale=locale,
                json_mode=json_mode,
                http_status=status_for(exc),
                csrf_token=str(form.get(self.csrf.form_field) or ""),
            )
        await self.store.record_use(token, claim.use_id or 0, state=USE_COMPLETED)
        return self._window_page(
            token,
            delegation,
            environment,
            state="completed",
            message="",
            error_code=None,
            result=result,
            remaining=claim.remaining,
            locale=locale,
            json_mode=json_mode,
            http_status=200,
            csrf_token=str(form.get(self.csrf.form_field) or ""),
        )

    def _window_refusal(
        self,
        token: str,
        delegation: Delegation,
        claim: UseClaim,
        environment: Any,
        locale: str,
        json_mode: bool,
        *,
        csrf_token: str,
    ) -> Page:
        mapping = {
            USE_EXPIRED: ("expired", 410, "delegation.expired", "This link has expired."),
            USE_REVOKED: ("expired", 410, "delegation.revoked", "This link was revoked."),
            USE_EXHAUSTED: (
                "failed",
                409,
                "delegation.exhausted",
                "This link has no uses left.",
            ),
            USE_SUBJECT_MISMATCH: (
                "invalid",
                403,
                "delegation.subject_mismatch",
                "This link belongs to someone else.",
            ),
        }
        state, status, code, message = mapping.get(
            claim.reason,
            ("invalid", 410, "delegation.invalid", "This link is invalid or has expired."),
        )
        return self._window_page(
            token,
            delegation,
            environment,
            state=state,
            message=message,
            error_code=code,
            result=None,
            remaining=claim.remaining,
            locale=locale,
            json_mode=json_mode,
            http_status=status,
            csrf_token=csrf_token,
        )

    def _window_page(
        self,
        token: str,
        delegation: Delegation,
        environment: Any,
        *,
        state: str,
        message: str,
        error_code: str | None,
        result: Any,
        remaining: int | None,
        locale: str,
        json_mode: bool,
        http_status: int,
        csrf_token: str,
    ) -> Page:
        note = None if remaining is None else f"{remaining} uses left"
        if json_mode:
            return json_page(
                contract.submission_payload(
                    state=state,
                    purpose=delegation.purpose,
                    error_code=error_code,
                    error_message=message or None,
                    result=result,
                    note=note,
                ),
                status=http_status,
            )
        return render_page(
            environment,
            "delegated_window.html",
            status=http_status,
            purpose=delegation.purpose,
            expires_at=_expiry(delegation),
            fields=dict(delegation.fields),
            form_path=f"{self.url_prefix}/{token}",
            csrf_field=self.csrf.form_field,
            csrf_token=csrf_token,
            locale=locale,
            state=state,
            message=message,
            error_code=error_code,
            result=result,
            remaining=remaining,
            uses=delegation.uses,
            max_uses=delegation.max_uses,
            note=note,
        )

    async def _execute(
        self,
        token: str,
        *,
        usage: Any,
        context: ActionContext,
        environment: Any,
        purpose: str,
        locale: str,
        json_mode: bool,
    ) -> Page:
        status = await self.store.status(token)
        if status is None:
            return self._invalid(locale, json_mode=json_mode)
        if status.state != STATE_APPROVED:
            return self._settled(status, locale=locale, json_mode=json_mode)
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
            outcome = await self.store.execute(token, subject=_subject(context), params=params)
        except AgentplaneError as exc:
            return await self._after_refusal(
                token, exc, environment, locale, json_mode=json_mode, purpose=purpose
            )
        if outcome is None:
            return self._invalid(locale, json_mode=json_mode)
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
            settled = await self.store.status(token)
            if settled is not None:
                return self._settled(settled, locale=locale, json_mode=json_mode)
            return self._error(environment, exc, locale, json_mode=json_mode, purpose=purpose)
        await self.store.finish(token, ok=True, result=result)
        settled = await self.store.status(token)
        if settled is None:
            return self._invalid(locale, json_mode=json_mode)
        return self._settled(settled, locale=locale, json_mode=json_mode, result=result)

    async def _snapshot(self, token: str, context: ActionContext) -> tuple[LinkStatus, Any] | None:
        """The link's current row and its usage, or ``None`` when not readable.

        A subject-bound link is only readable by its subject, so this is also
        the check a terminal answer must pass: another person's browser learns
        nothing about a link it could not have redeemed.
        """
        status = await self.store.status(token)
        if status is None:
            return None
        usage = await self.store.get_usage(status.purpose)
        if usage is None:
            return None
        if usage.subject_binding:
            subject = _subject(context)
            if subject is None or subject != status.subject:
                return None
        return status, usage

    async def _after_refusal(
        self,
        token: str,
        exc: AgentplaneError,
        environment: Any,
        locale: str,
        *,
        json_mode: bool,
        purpose: str | None = None,
    ) -> Page:
        """A store refusal, unless the link moved on in the meantime.

        ``StateConflict`` after a lost answer means another submission already
        decided or executed; the row is the truth, so it is reported instead
        of an error the person cannot act on.
        """
        current = await self.store.status(token)
        if current is not None and current.state not in (STATE_PENDING, STATE_APPROVED):
            return self._settled(current, locale=locale, json_mode=json_mode)
        return self._error(environment, exc, locale, json_mode=json_mode, purpose=purpose)

    async def _refuse(
        self,
        environment: Any,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None,
        locale: str,
        *,
        json_mode: bool,
    ) -> Page | None:
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return self._forbidden(locale, json_mode=json_mode)
        if self.step_up is not None:
            try:
                await self.step_up(self._context(ctx))
            except ReauthenticationRequired:
                raise
            except AgentplaneError as exc:
                return self._error(environment, exc, locale, json_mode=json_mode)
        return None

    def _context(self, ctx: ActionContext | None) -> ActionContext:
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        return context

    def _forbidden(self, locale: str, *, json_mode: bool) -> Page:
        message = "CSRF token missing or mismatched."
        if json_mode:
            return json_page(
                contract.refused_payload(
                    state=contract.STATE_FAILED,
                    error_code="forbidden",
                    error_message=message,
                ),
                status=403,
            )
        return render_page(
            self._environment_for(locale),
            "delegated_forbidden.html",
            status=403,
            message=message,
            locale=locale,
        )

    def _decided(
        self,
        environment: Any,
        purpose: str,
        decision_state: str,
        *,
        decision: str | None,
        locale: str,
        json_mode: bool,
    ) -> Page:
        if json_mode:
            return json_page(
                contract.submission_payload(
                    state=decision_state, purpose=purpose, decision=decision
                )
            )
        return render_page(
            environment,
            "delegated_decided.html",
            purpose=purpose,
            decision=decision_state,
            locale=locale,
        )

    def _settled(
        self,
        status: LinkStatus,
        *,
        locale: str,
        json_mode: bool,
        note: str = "",
        result: Any = None,
    ) -> Page:
        """Report the state a redeemed link reached (idempotent read)."""
        return self._terminal(
            state=contract.page_state(status.state),
            purpose=status.purpose,
            decision=status.decision,
            error_code=status.error_code,
            error_message=status.error_message,
            result=result,
            note=note,
            locale=locale,
            json_mode=json_mode,
            http_status=200,
        )

    def _terminal(
        self,
        *,
        state: str,
        purpose: str | None,
        decision: str | None,
        error_code: str | None,
        error_message: str | None,
        result: Any,
        note: str,
        locale: str,
        json_mode: bool,
        http_status: int,
    ) -> Page:
        if json_mode:
            return json_page(
                contract.submission_payload(
                    state=state,
                    purpose=purpose,
                    decision=decision,
                    error_code=error_code,
                    error_message=error_message,
                    result=result,
                    note=note,
                ),
                status=http_status,
            )
        return render_page(
            self._environment_for(locale),
            "delegated_terminal.html",
            state=state,
            purpose=purpose,
            decision=decision,
            error_code=error_code,
            error_message=error_message,
            result=pretty(result) if result is not None else "",
            note=note,
            locale=locale,
        )

    def _error(
        self,
        environment: Any,
        exc: AgentplaneError,
        locale: str,
        *,
        json_mode: bool,
        purpose: str | None = None,
    ) -> Page:
        if json_mode:
            return json_page(
                contract.refused_payload(
                    state=contract.STATE_FAILED,
                    error_code=str(exc.code),
                    error_message=str(exc),
                    purpose=purpose,
                ),
                status=status_for(exc),
            )
        return render_page(
            environment,
            "delegated_forbidden.html",
            status=status_for(exc),
            message=str(exc),
            locale=locale,
        )

    def _invalid(self, locale: str = "en", *, json_mode: bool = False) -> Page:
        message = INVALID_MESSAGE
        if json_mode:
            return json_page(
                contract.refused_payload(
                    state=contract.STATE_INVALID,
                    error_code="delegation.invalid",
                    error_message=message,
                ),
                status=INVALID_STATUS,
            )
        return render_page(
            self._environment_for(locale),
            "delegated_invalid.html",
            status=INVALID_STATUS,
            message=message,
            error_code="delegated.invalid",
            locale=locale,
        )


def _subject(ctx: ActionContext) -> str | None:
    return ctx.identity.subject if ctx.identity is not None else None


def _expiry(delegation: Any) -> str:
    expires = delegation.expires_at
    return expires.isoformat() if expires is not None else ""


def _result_note(status: LinkStatus) -> str:
    """Why this read returned no payload (the payload itself is one-time)."""
    if status.result_mode == RESULT_NONE:
        return "This purpose does not return a result."
    if status.result_mode == RESULT_DECISION:
        return "This purpose reports its decision only."
    return "This result could be read once; it is not available now."
