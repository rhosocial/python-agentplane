# src/rhosocial/agentplane/security/delegated/client/async_.py

"""Async MCP-side client: request a link over REST and wait for redemption.

Never imports ``client/sync.py``. Same method names as the sync client.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from ..base import (
    DEFAULT_POLL_INTERVAL,
    DEFAULT_WAIT_SECONDS,
    DelegatedLink,
    DelegationResult,
)


@runtime_checkable
class AsyncLinkTransport(Protocol):
    """HTTP transport provided by the shell adapter (async)."""

    async def request_link(self, purpose: str, **fields: Any) -> dict[str, Any]: ...

    async def link_state(self, token: str) -> str | None: ...


def _parse_link(data: dict[str, Any]) -> DelegatedLink:
    expires = data.get("expires_at")
    if isinstance(expires, str):
        parsed = datetime.fromisoformat(expires)
    elif isinstance(expires, datetime):
        parsed = expires
    else:
        raise ValueError("link response is missing expires_at")
    return DelegatedLink(uuid=str(data["uuid"]), url=str(data["url"]), expires_at=parsed)


class AsyncDelegatedLinkRestService:
    """Async client service. Config (base_url, bearer) lives in the transport."""

    def __init__(
        self,
        transport: AsyncLinkTransport,
        *,
        wait_seconds: int = DEFAULT_WAIT_SECONDS,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
    ) -> None:
        self.transport = transport
        self.wait_seconds = wait_seconds
        self.poll_interval = poll_interval

    async def request_link(self, *, purpose: str, **fields: Any) -> DelegatedLink:
        return _parse_link(await self.transport.request_link(purpose, **fields))

    async def wait_for(self, token: str, *, timeout: float | None = None) -> DelegationResult:
        budget = self.wait_seconds if timeout is None else timeout
        deadline = asyncio.get_running_loop().time() + budget
        while True:
            state = await self.transport.link_state(token)
            if state in ("approved", "executed", "completed"):
                return DelegationResult(status="completed", data=token)
            if state == "denied":
                return DelegationResult(status="declined")
            if state in ("failed", "cancelled"):
                return DelegationResult(status=state)
            if state == "expired":
                return DelegationResult(status="expired")
            if state is None:
                return DelegationResult(status="invalid")
            if asyncio.get_running_loop().time() >= deadline:
                return DelegationResult(status="timeout")
            await asyncio.sleep(self.poll_interval)
