# src/rhosocial/agentplane/core/connection/sync.py

"""Sync connection seam: borrow a connection for one database operation.

The contract (D12): **the connection's lifetime equals one database operation,
not one request, MCP session or CLI command.** A shell never opens a
request-level scope; an Action borrows inside its SQL section only.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any, Protocol, runtime_checkable

from ...errors import StorageUnavailable

#: Fail fast: a request must not queue for 30 seconds at the pool door.
DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 2.0


@runtime_checkable
class ConnectionSource(Protocol):
    """A backend that can hand out one connection scope."""

    def connection(
        self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    ) -> AbstractContextManager[Any]: ...


@contextmanager
def borrow(
    source: ConnectionSource,
    *,
    timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
) -> Iterator[Any]:
    """Borrow one connection and map acquire timeouts to ``service_unavailable``.

    Acquire happens at ``__enter__``; a ``TimeoutError`` raised there means the
    pool could not hand out a connection in time and is answered as 503 rather
    than as a hung request. Nested borrows are the backend's business: a
    ContextVar-bound backend must reuse the outer connection instead of
    acquiring a second one.
    """
    try:
        scope = source.connection(timeout=timeout)
    except TimeoutError as exc:
        raise StorageUnavailable(
            "could not acquire a database connection",
            details={"timeout_seconds": timeout},
        ) from exc
    try:
        with scope as handle:
            yield handle
    except TimeoutError as exc:
        raise StorageUnavailable(
            "could not acquire a database connection",
            details={"timeout_seconds": timeout},
        ) from exc
