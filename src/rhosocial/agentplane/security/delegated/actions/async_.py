# src/rhosocial/agentplane/security/delegated/actions/async_.py

"""Async delegated-link actions and their ActionSpec factory.

Never imports ``actions/sync.py``. Same ids and semantics as the sync track.
"""

from __future__ import annotations

from typing import Any

from ....action.async_ import AsyncAction
from ....actions import ActionSpec, RestBinding
from ....context import ActionContext
from ..base import DelegatedIssueInput, DelegatedStateInput
from ..store.async_ import AsyncDelegatedLinkStore

DEFAULT_PREFIX = "/auth/delegated-links"


class AsyncIssueDelegatedLink(AsyncAction):
    """Register a one-time link for a purpose; return only uuid/url/expiry."""

    def __init__(self, store: AsyncDelegatedLinkStore) -> None:
        self._store = store

    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedIssueInput = ctx.input
        link = await self._store.issue(purpose=data.purpose, **data.fields)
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
