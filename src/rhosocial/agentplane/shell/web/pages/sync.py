# src/rhosocial/agentplane/shell/web/pages/sync.py

"""Sync delegated confirmation pages. Never imports ``pages/async_.py``.

The browser flow is two audited steps behind one submission: POST decides, and
(by default) the approved grant is executed immediately afterwards. A deny is
terminal and renders the decided page. Grant window, execution count and
parameter equality are the store's rules, not this module's.

The page is one page. A submission may be answered as HTML (the no-JS
fallback) or as the JSON document an in-place ``fetch`` reads; either way a
second submission of an already redeemed link reports the state it reached
instead of a 410.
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
    RESULT_DECISION,
    RESULT_NONE,
    STATE_APPROVED,
    STATE_DENIED,
    STATE_PENDING,
    Delegation,
    LinkForwarder,
    LinkStatus,
    map_params,
)
from ....security.delegated.store.sync import DelegatedLinkStore
from ...rest.errors import status_for
from .. import delegated_json as contract
from ..base import Page, environment, json_page, pretty, render_page

INVALID_STATUS = 410

#: The message a link that is unknown, expired or already used answers with.
INVALID_MESSAGE = "This link is invalid, expired or already used."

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
        json_mode: bool = False,
    ) -> Page:
        """Record the decision, then execute an approval when configured to.

        ``json_mode`` selects the answer's media type only; the sequence, the
        store's transitions and the audit trail are identical on both paths.
        """
        refusal = self._refuse(form, csrf_cookie, ctx, json_mode=json_mode)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        snapshot = self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(json_mode=json_mode)
        status, usage = snapshot
        if status.state == STATE_PENDING:
            delegation = self.store.check(token, subject=_subject(context))
            if delegation is None or delegation.usage is None:
                return self._invalid(json_mode=json_mode)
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
                return self._after_refusal(token, exc, json_mode=json_mode)
            if outcome is None:
                return self._invalid(json_mode=json_mode)
            if outcome.state == STATE_DENIED:
                return self._decided(
                    delegation.purpose,
                    "denied",
                    decision=decision,
                    json_mode=json_mode,
                )
            if not self.execute_on_approve:
                return self._decided(
                    delegation.purpose,
                    "approved",
                    decision=decision,
                    json_mode=json_mode,
                )
            return self._execute(
                token,
                usage=delegation.usage,
                context=context,
                purpose=delegation.purpose,
                json_mode=json_mode,
            )
        if status.state == STATE_APPROVED:
            # The decision was recorded by an earlier submission whose answer
            # was lost; re-deciding would be a second decision, so only the
            # guarded execution is repeated (the store caps it).
            if not self.execute_on_approve:
                return self._decided(
                    status.purpose,
                    "approved",
                    decision=status.decision,
                    json_mode=json_mode,
                )
            return self._execute(
                token,
                usage=usage,
                context=context,
                purpose=status.purpose,
                json_mode=json_mode,
            )
        # denied / completed / failed / expired / cancelled / executed: the
        # link already has an answer, and that answer is what a resubmit reads.
        return self._settled(status, json_mode=json_mode)

    # --- POST: execute -----------------------------------------------------

    def execute(
        self,
        token: str,
        *,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None = None,
        json_mode: bool = False,
    ) -> Page:
        """Execute an already approved grant (the separate-submission flow)."""
        refusal = self._refuse(form, csrf_cookie, ctx, json_mode=json_mode)
        if refusal is not None:
            return refusal
        context = self._context(ctx)
        snapshot = self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(json_mode=json_mode)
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
                json_mode=json_mode,
                http_status=409,
            )
        if status.state != STATE_APPROVED:
            return self._settled(status, json_mode=json_mode)
        return self._execute(
            token,
            usage=usage,
            context=context,
            purpose=status.purpose,
            json_mode=json_mode,
        )

    # --- GET: result -------------------------------------------------------

    def result(
        self,
        token: str,
        *,
        ctx: ActionContext | None = None,
        json_mode: bool = False,
    ) -> Page:
        """Read a payload result once; a second read explains, not 410."""
        context = self._context(ctx)
        payload = self.store.view_result(token, subject=_subject(context))
        if payload is not None:
            if json_mode:
                return json_page(
                    contract.submission_payload(state=contract.STATE_COMPLETED, result=payload)
                )
            return render_page(
                self._env,
                "delegated_result.html",
                result=pretty(payload),
            )
        snapshot = self._snapshot(token, context)
        if snapshot is None:
            return self._invalid(json_mode=json_mode)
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
                json_mode=json_mode,
                http_status=409,
            )
        return self._settled(status, json_mode=json_mode, note=_result_note(status))

    # --- internals ---------------------------------------------------------

    def _execute(
        self,
        token: str,
        *,
        usage: Any,
        context: ActionContext,
        purpose: str,
        json_mode: bool,
    ) -> Page:
        status = self.store.status(token)
        if status is None:
            return self._invalid(json_mode=json_mode)
        if status.state != STATE_APPROVED:
            return self._settled(status, json_mode=json_mode)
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
            outcome = self.store.execute(token, subject=_subject(context), params=params)
        except AgentplaneError as exc:
            return self._after_refusal(token, exc, json_mode=json_mode, purpose=purpose)
        if outcome is None:
            return self._invalid(json_mode=json_mode)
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
            settled = self.store.status(token)
            if settled is not None:
                return self._settled(settled, json_mode=json_mode)
            return self._error(exc, json_mode=json_mode, purpose=purpose)
        self.store.finish(token, ok=True, result=result)
        settled = self.store.status(token)
        if settled is None:
            return self._invalid(json_mode=json_mode)
        return self._settled(settled, json_mode=json_mode, result=result)

    def _snapshot(self, token: str, context: ActionContext) -> tuple[LinkStatus, Any] | None:
        """The link's current row and its usage, or ``None`` when not readable."""
        status = self.store.status(token)
        if status is None:
            return None
        usage = self.store.get_usage(status.purpose)
        if usage is None:
            return None
        if usage.subject_binding:
            subject = _subject(context)
            if subject is None or subject != status.subject:
                return None
        return status, usage

    def _after_refusal(
        self,
        token: str,
        exc: AgentplaneError,
        *,
        json_mode: bool,
        purpose: str | None = None,
    ) -> Page:
        """A store refusal, unless the link moved on in the meantime."""
        current = self.store.status(token)
        if current is not None and current.state not in (STATE_PENDING, STATE_APPROVED):
            return self._settled(current, json_mode=json_mode)
        return self._error(exc, json_mode=json_mode, purpose=purpose)

    def _refuse(
        self,
        form: Mapping[str, str],
        csrf_cookie: str | None,
        ctx: ActionContext | None,
        *,
        json_mode: bool,
    ) -> Page | None:
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return self._forbidden(json_mode=json_mode)
        if self.step_up is not None:
            try:
                self.step_up(self._context(ctx))
            except ReauthenticationRequired:
                raise
            except AgentplaneError as exc:
                return self._error(exc, json_mode=json_mode)
        return None

    def _context(self, ctx: ActionContext | None) -> ActionContext:
        context = ctx or ActionContext()
        context.transport.setdefault("name", "web")
        return context

    def _forbidden(self, *, json_mode: bool) -> Page:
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
            self._env,
            "delegated_forbidden.html",
            status=403,
            message=message,
        )

    def _decided(
        self,
        purpose: str,
        decision_state: str,
        *,
        decision: str | None,
        json_mode: bool,
    ) -> Page:
        if json_mode:
            return json_page(
                contract.submission_payload(
                    state=decision_state, purpose=purpose, decision=decision
                )
            )
        return render_page(
            self._env,
            "delegated_decided.html",
            purpose=purpose,
            decision=decision_state,
        )

    def _settled(
        self,
        status: LinkStatus,
        *,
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
            self._env,
            "delegated_terminal.html",
            state=state,
            purpose=purpose,
            decision=decision,
            error_code=error_code,
            error_message=error_message,
            result=pretty(result) if result is not None else "",
            note=note,
        )

    def _error(
        self,
        exc: AgentplaneError,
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
            self._env,
            "delegated_forbidden.html",
            status=status_for(exc),
            message=str(exc),
        )

    def _invalid(self, *, json_mode: bool = False) -> Page:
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
            self._env,
            "delegated_invalid.html",
            status=INVALID_STATUS,
            message=message,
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
