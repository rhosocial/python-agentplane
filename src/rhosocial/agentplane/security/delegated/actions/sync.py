# src/rhosocial/agentplane/security/delegated/actions/sync.py

"""Sync delegated-link actions and their ActionSpec factory.

The issue endpoint is the only path by which a caller (MCP over REST) can
create a link; the response carries no private field. The state endpoint lets
a waiting caller poll. Both require a resolved identity: the link itself is a
random uuid, but issuing one is an authenticated act.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from ....action.sync import Action
from ....actions import ActionSpec, RestBinding
from ....context import ActionContext
from ....errors import NotFound
from ..base import (
    DelegatedIssueInput,
    DelegatedPurposesInput,
    DelegatedStateInput,
    actor_requester,
    describe_usage,
)
from ..store.sync import DelegatedLinkStore

DEFAULT_PREFIX = "/auth/delegated-links"


class IssueDelegatedLink(Action):
    """Register a one-time link for a purpose; return only uuid/url/expiry."""

    def __init__(self, store: DelegatedLinkStore) -> None:
        self._store = store

    def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedIssueInput = ctx.input
        link = self._store.issue(
            purpose=data.purpose,
            requester=actor_requester(ctx),
            reason_codes=data.reason_codes,
            **data.fields,
        )
        usage = self._store.get_usage(data.purpose)
        parts = urlsplit(link.url)
        return {
            "uuid": link.uuid,
            "url": link.url,
            "display_origin": (
                f"{parts.scheme}://{parts.netloc}" if parts.netloc else ""
            ),
            "purpose_label": (usage.label or usage.purpose) if usage else data.purpose,
            "expires_at": link.expires_at.isoformat(),
        }


class LinkState(Action):
    """Report a link's state: pending | approved | executed | completed | ..."""

    def __init__(self, store: DelegatedLinkStore) -> None:
        self._store = store

    def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedStateInput = ctx.input
        return {"state": self._store.state(data.token) or "unknown"}


class LinkStatusView(Action):
    """The requester's bounded view of one link (delegated_status)."""

    def __init__(self, store: DelegatedLinkStore) -> None:
        self._store = store

    def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedStateInput = ctx.input
        status = self._store.status(data.token, requester=actor_requester(ctx))
        if status is None:
            return {"token": data.token, "state": "unknown"}
        return status.as_dict()


class ListDelegatedPurposes(Action):
    """Describe the registered purposes and the reasons each accepts."""

    def __init__(self, store: DelegatedLinkStore) -> None:
        self._store = store

    def run(self, ctx: ActionContext) -> dict[str, Any]:
        data: DelegatedPurposesInput = ctx.input
        usages = self._store.list_usages()
        if data.purpose:
            usages = tuple(u for u in usages if u.purpose == data.purpose)
            if not usages:
                raise NotFound(f"no such delegated purpose: {data.purpose}")
        return {"purposes": [describe_usage(u, data.locale) for u in usages]}


def delegated_link_specs(
    store: DelegatedLinkStore,
    *,
    issue_scope: str,
    state_scope: str,
    prefix: str = DEFAULT_PREFIX,
) -> tuple[ActionSpec, ...]:
    """Specs for the two framework-provided REST endpoints (sync track)."""
    return (
        ActionSpec(
            id="delegated.issue",
            action=IssueDelegatedLink(store),
            track="sync",
            summary="issue a one-time delegated action link",
            input=DelegatedIssueInput,
            scopes=frozenset({issue_scope}),
            effect="write",
            idempotent=False,
            rest=RestBinding(path=prefix, method="POST"),
        ),
        ActionSpec(
            id="delegated.state",
            action=LinkState(store),
            track="sync",
            summary="report a delegated link's state",
            input=DelegatedStateInput,
            scopes=frozenset({state_scope}),
            effect="read",
            rest=RestBinding(path=f"{prefix}/{{token}}/state", method="GET"),
        ),
        ActionSpec(
            id="delegated.status",
            action=LinkStatusView(store),
            track="sync",
            summary="report a delegated link's bounded status",
            input=DelegatedStateInput,
            scopes=frozenset({state_scope}),
            effect="read",
            idempotent=True,
            rest=RestBinding(path=f"{prefix}/{{token}}/status", method="GET"),
        ),
        ActionSpec(
            id="delegated.purposes",
            action=ListDelegatedPurposes(store),
            track="sync",
            summary="list delegated purposes and their reason vocabularies",
            input=DelegatedPurposesInput,
            scopes=frozenset({state_scope}),
            effect="read",
            idempotent=True,
            rest=RestBinding(path=f"{prefix}/purposes", method="GET"),
        ),
    )
