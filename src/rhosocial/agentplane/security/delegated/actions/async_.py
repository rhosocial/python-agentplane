# src/rhosocial/agentplane/security/delegated/actions/async_.py

"""Async delegated-link actions and their ActionSpec factories.

Never imports ``actions/sync.py``. The REST specs mirror the sync track's ids
and semantics; the MCP tools (request / wait) are async-only.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any

from ....action.async_ import AsyncAction
from ....actions import ActionSpec, McpBinding, RestBinding
from ....context import ActionContext
from ..base import (
    DEFAULT_POLL_INTERVAL,
    DelegatedIssueInput,
    DelegatedStateInput,
    DelegatedWaitInput,
)
from ..store.async_ import AsyncDelegatedLinkStore

DEFAULT_PREFIX = "/auth/delegated-links"


class AsyncIssueDelegatedLink(AsyncAction):
    """Register a one-time link for a purpose; return only uuid/url/expiry."""

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedIssueInput = ctx.input
        link = await self._store.issue(
            purpose=data.purpose, reason_codes=data.reason_codes, **data.fields
        )
        return {
            "uuid": link.uuid,
            "url": link.url,
            "expires_at": link.expires_at.isoformat(),
        }


class AsyncLinkState(AsyncAction):
    """Report a link's state: pending | redeemed | expired | unknown."""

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
            state = await self._store.state(data.token)
            if state is None:
                return {"status": "invalid", "data": None}
            if state == "redeemed":
                return {"status": "completed", "data": {"uuid": data.token}}
            if state == "expired":
                return {"status": "expired", "data": None}
            remaining = deadline - _now(self._clock)
            if remaining <= 0:
                return {"status": "timeout", "data": None}
            await _sleep(self._sleep, min(self._poll_interval, remaining))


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
            summary="wait for a delegated link to be redeemed or to expire",
            input=DelegatedWaitInput,
            scopes=frozenset(),
            effect="read",
            idempotent=True,
            surfaces=frozenset({"mcp"}),
            mcp=McpBinding(tool="delegated_wait"),
        ),
    )
