# src/rhosocial/agentplane/core/connection/async_.py

"""Async connection seam: borrow a connection for one database operation.

Never imports ``core/connection/sync.py``. Same D12 contract: the connection's
lifetime equals one database operation, not one MCP session or request.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, Protocol, runtime_checkable

from ...errors import StorageUnavailable

#: Fail fast: a request must not queue for 30 seconds at the pool door.
DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 2.0


@runtime_checkable
class AsyncConnectionSource(Protocol):
    """A backend that can hand out one async connection scope."""

    def connection(
        self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    ) -> AbstractAsyncContextManager[Any]: ...


@asynccontextmanager
async def borrow(
    source: AsyncConnectionSource,
    *,
    timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
) -> AsyncIterator[Any]:
    """Borrow one connection and map acquire timeouts to ``service_unavailable``.

    Acquire happens at ``__aenter__``; an ``asyncio.TimeoutError`` raised there
    means the pool could not hand out a connection in time and is answered as
    503 rather than as a hung tool call.
    """
    try:
        scope = source.connection(timeout=timeout)
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise StorageUnavailable(
            "could not acquire a database connection",
            details={"timeout_seconds": timeout},
        ) from exc
    try:
        async with scope as handle:
            yield handle
    except (TimeoutError, asyncio.TimeoutError) as exc:
        raise StorageUnavailable(
            "could not acquire a database connection",
            details={"timeout_seconds": timeout},
        ) from exc
