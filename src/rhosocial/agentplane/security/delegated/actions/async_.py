# src/rhosocial/agentplane/security/delegated/actions/async_.py

"""Async delegated-link actions and their ActionSpec factories.

Never imports ``actions/sync.py``. The REST specs mirror the sync track's ids
and semantics; the MCP tools (request / wait) are async-only.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from urllib.parse import urlsplit

from ....action.async_ import AsyncAction
from ....actions import ActionSpec, McpBinding, RestBinding
from ....context import ActionContext
from ....errors import ElicitationInvalidResponse, ElicitationUnavailable, NotFound
from ..base import (
    DEFAULT_POLL_INTERVAL,
    ELICITATION_ACTIONS,
    DelegatedIssueInput,
    DelegatedPurposesInput,
    DelegatedStateInput,
    DelegatedWaitInput,
    actor_requester,
    describe_usage,
)
from ..store.async_ import AsyncDelegatedLinkStore

log = logging.getLogger(__name__)

DEFAULT_PREFIX = "/auth/delegated-links"


class AsyncIssueDelegatedLink(AsyncAction):
    """Register a one-time link for a purpose; return only uuid/url/expiry."""

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedIssueInput = ctx.input
        link = await self._store.issue(
            purpose=data.purpose,
            requester=actor_requester(ctx),
            reason_codes=data.reason_codes,
            **data.fields,
        )
        usage = await self._store.get_usage(data.purpose)
        parts = urlsplit(link.url)
        return {
            "uuid": link.uuid,
            "url": link.url,
            "display_origin": (f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""),
            "purpose_label": (usage.label or usage.purpose) if usage else data.purpose,
            "expires_at": link.expires_at.isoformat(),
        }


class AsyncLinkState(AsyncAction):
    """Report a link's state: pending | approved | executed | completed | ..."""

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedStateInput = ctx.input
        return {"state": await self._store.state(data.token) or "unknown"}


class AsyncWaitForDelegatedLink(AsyncAction):
    """Long-poll a link's public state, bounded by the caller's timeout.

    Only ``state()`` is observed: the private fields carried by the link never
    reach this action's result. The wait is idempotent (it only reads) and the
    total sleep never exceeds the requested timeout.
    """

    def __init__(
        self,
        store: AsyncDelegatedLinkStore,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
    ) -> None:
        if poll_interval <= 0:
            raise ValueError("poll_interval must be positive")
        self._store = store
        self._poll_interval = poll_interval
        self._clock = clock
        self._sleep = sleep

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedWaitInput = ctx.input
        deadline = _now(self._clock) + data.timeout
        while True:
            view = await self._store.status(data.token)
            if view is None:
                return {"status": "invalid", "data": None}
            state = view.state
            if state in ("approved", "executed", "completed"):
                await _complete_elicitation(ctx, self._store, data.token)
                return {"status": "completed", "data": {"uuid": data.token}}
            if state == "denied":
                await _complete_elicitation(ctx, self._store, data.token)
                return {"status": "declined", "data": None}
            if state in ("failed", "cancelled"):
                await _complete_elicitation(ctx, self._store, data.token)
                outcome: dict[str, Any] = {"status": state, "data": None}
                if view.error_code:
                    # A failure without its reason makes the caller open the
                    # page just to learn what to fix.
                    outcome["error_code"] = view.error_code
                if view.error_message:
                    outcome["error_message"] = view.error_message
                return outcome
            if state == "expired":
                await _complete_elicitation(ctx, self._store, data.token)
                return {"status": "expired", "data": None}
            remaining = deadline - _now(self._clock)
            if remaining <= 0:
                return {"status": "timeout", "data": None}
            await _sleep(self._sleep, min(self._poll_interval, remaining))


async def request_elicitation(
    store: AsyncDelegatedLinkStore,
    ctx: ActionContext,
    *,
    message: str,
    url: str,
    elicitation_id: str,
) -> str | None:
    """Ask the host to present ``url``; record that it was actually asked.

    The answer is the host's action (``accept`` / ``decline`` / ``cancel``) or
    ``None`` when the link has to be shown in the tool result instead. None of
    the actions approves anything: the decision still comes from the
    confirmation page and ``delegated_wait``.

    The delivery is recorded only *after* the host answered, and only for the
    conversation it answered on. That record is what entitles that same
    conversation to a completion notification later; a request that never left
    the process entitles nobody.

    Falling back is the normal path, so it is quiet: no capability and no back
    channel are expected shapes, not errors. A malformed answer or an
    unexpected failure is worth a warning -- without a stack for the malformed
    answer, because it says something about the peer rather than about this
    process -- and still falls back. A link is never lost because showing it
    failed.
    """
    elicitation = ctx.transport.get("elicitation")
    if elicitation is None:
        log.debug("this shell has no URL elicitation capability")
        return None
    try:
        supported = bool(getattr(elicitation, "supports_url", False))
    except Exception as exc:  # noqa: BLE001 - an unreadable capability is "no"
        log.warning("URL elicitation capability could not be read: %s", exc)
        return None
    if not supported:
        log.debug("this MCP client cannot present a URL right now")
        return None
    try:
        answer: Any = await elicitation.url(message=message, url=url, elicitation_id=elicitation_id)
    except ElicitationUnavailable as exc:
        log.debug("URL elicitation is unavailable: %s", exc)
        return None
    except ElicitationInvalidResponse as exc:
        log.warning("the host answered a URL elicitation with no usable action: %s", exc)
        return None
    except Exception as exc:  # noqa: BLE001 - fall back to showing the URL
        log.warning("URL elicitation failed: %s", exc, exc_info=True)
        return None
    action = getattr(answer, "value", answer)
    if not isinstance(action, str) or action not in ELICITATION_ACTIONS:
        log.warning("the host answered a URL elicitation with %r", answer)
        return None
    session = getattr(elicitation, "session", "")
    if isinstance(session, str) and session:
        try:
            await store.record_elicitation(elicitation_id, session=session)
        except Exception as exc:  # noqa: BLE001 - the answer still happened
            log.warning("could not record the URL elicitation: %s", exc, exc_info=True)
    return action


async def _complete_elicitation(
    ctx: ActionContext,
    store: AsyncDelegatedLinkStore,
    token: str,
) -> None:
    """Tell the conversation the link was shown to that the outcome is in.

    Only that conversation, and only once: the claim is atomic and consumes the
    notification. A client that was never asked, a different session asking for
    the same token, and a second read of a terminal state all send nothing.
    """
    elicitation = ctx.transport.get("elicitation")
    if elicitation is None:
        return
    session = getattr(elicitation, "session", "")
    if not isinstance(session, str) or not session:
        return
    try:
        claimed = await store.claim_elicitation_completion(token, session=session)
    except Exception as exc:  # noqa: BLE001 - a notification changes no state
        log.debug("could not claim the elicitation completion: %s", exc)
        return
    if not claimed:
        return
    try:
        await elicitation.complete(token)
    except Exception as exc:  # noqa: BLE001 - a notification failure changes no state
        log.debug("could not send the elicitation completion: %s", exc)


def _now(clock: Callable[[], float] | None) -> float:
    return clock() if clock is not None else asyncio.get_running_loop().time()


async def _sleep(
    sleep: Callable[[float], Awaitable[None]] | None,
    delay: float,
) -> None:
    if sleep is not None:
        await sleep(delay)
    else:
        await asyncio.sleep(delay)


class AsyncLinkStatusView(AsyncAction):
    """The requester's bounded view of one link (delegated_status)."""

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedStateInput = ctx.input
        status = await self._store.status(data.token, requester=actor_requester(ctx))
        if status is None:
            return {"token": data.token, "state": "unknown"}
        return status.as_dict()


class AsyncListDelegatedPurposes(AsyncAction):
    """Describe the registered purposes and the reasons each accepts.

    The vocabulary is data, not a schema: a code can be added or retired
    without editing a tool definition, and a caller reads the current list at
    call time.
    """

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedPurposesInput = ctx.input
        usages = await self._store.list_usages()
        if data.purpose:
            usages = tuple(u for u in usages if u.purpose == data.purpose)
            if not usages:
                raise NotFound(f"no such delegated purpose: {data.purpose}")
        return {"purposes": [describe_usage(u, data.locale) for u in usages]}


def async_delegated_link_specs(
    store: AsyncDelegatedLinkStore,
    *,
    issue_scope: str,
    state_scope: str,
    prefix: str = DEFAULT_PREFIX,
) -> tuple[ActionSpec, ...]:
    """Specs for the two framework-provided REST endpoints (async track)."""
    return (
        ActionSpec(
            id="delegated.issue",
            action=AsyncIssueDelegatedLink(store),
            track="async",
            summary="issue a one-time delegated action link",
            input=DelegatedIssueInput,
            scopes=frozenset({issue_scope}),
            effect="write",
            idempotent=False,
            rest=RestBinding(path=prefix, method="POST"),
        ),
        ActionSpec(
            id="delegated.state",
            action=AsyncLinkState(store),
            track="async",
            summary="report a delegated link's state",
            input=DelegatedStateInput,
            scopes=frozenset({state_scope}),
            effect="read",
            rest=RestBinding(path=f"{prefix}/{{token}}/state", method="GET"),
        ),
        ActionSpec(
            id="delegated.status",
            action=AsyncLinkStatusView(store),
            track="async",
            summary="report a delegated link's bounded status",
            input=DelegatedStateInput,
            scopes=frozenset({state_scope}),
            effect="read",
            idempotent=True,
            rest=RestBinding(path=f"{prefix}/{{token}}/status", method="GET"),
        ),
        ActionSpec(
            id="delegated.purposes",
            action=AsyncListDelegatedPurposes(store),
            track="async",
            summary="list delegated purposes and their reason vocabularies",
            input=DelegatedPurposesInput,
            scopes=frozenset({state_scope}),
            effect="read",
            idempotent=True,
            rest=RestBinding(path=f"{prefix}/purposes", method="GET"),
        ),
    )


def async_delegated_mcp_specs(
    store: AsyncDelegatedLinkStore,
    *,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
) -> tuple[ActionSpec, ...]:
    """Specs for the framework-provided MCP tools (async track).

    Scopes are deliberately empty: the application supplies them per action
    through its access configuration. ``request`` issues a link and returns
    only uuid/url/expires_at; ``wait`` observes the public state and never
    returns the link's private fields.
    """
    return (
        ActionSpec(
            id="delegated.request",
            action=AsyncIssueDelegatedLink(store),
            track="async",
            summary="request a one-time delegated action link",
            input=DelegatedIssueInput,
            scopes=frozenset(),
            effect="write",
            idempotent=False,
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="delegated_request"),
        ),
        ActionSpec(
            id="delegated.wait",
            action=AsyncWaitForDelegatedLink(store, poll_interval=poll_interval),
            track="async",
            summary="wait for a delegated link to be decided or to expire",
            input=DelegatedWaitInput,
            scopes=frozenset(),
            effect="read",
            idempotent=True,
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="delegated_wait"),
        ),
        ActionSpec(
            id="delegated.purposes",
            action=AsyncListDelegatedPurposes(store),
            track="async",
            summary=(
                "list delegated purposes and the reason codes each accepts; "
                "read this before choosing reason_codes"
            ),
            input=DelegatedPurposesInput,
            scopes=frozenset(),
            effect="read",
            idempotent=True,
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="delegated_purposes"),
        ),
        ActionSpec(
            id="delegated.status",
            action=AsyncLinkStatusView(store),
            track="async",
            summary=(
                "report a delegated link's status without waiting: state, "
                "decision, failure reason, grant window, executions and an "
                "available result"
            ),
            input=DelegatedStateInput,
            scopes=frozenset(),
            effect="read",
            idempotent=True,
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="delegated_status"),
        ),
    )
