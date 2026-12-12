# src/rhosocial/agentplane/core/storage/async_.py

"""Async storage seam. Never imports ``core/storage/sync.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any

from ..connection.async_ import DEFAULT_ACQUIRE_TIMEOUT_SECONDS
from .base import SchemaState, TablePrefix


class AsyncStorageModule(ABC):
    """What an async application plugs in for persistence."""

    prefix: TablePrefix

    @abstractmethod
    def connection(
        self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    ) -> AbstractAsyncContextManager[Any]:
        """Open one connection scope. Acquire happens at ``__aenter__``."""

    @abstractmethod
    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        """One short round trip answering "can I answer right now"."""

    @abstractmethod
    def schema_state(self) -> SchemaState:
        """Snapshot of missing tables, checked once at startup."""


class AsyncNullStorage(AsyncStorageModule):
    """The no-database answer: the scope is a no-op, ping is vacuously true."""

    def __init__(self) -> None:
        self.prefix = TablePrefix("")

    @asynccontextmanager
    async def connection(
        self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    ) -> AsyncIterator[None]:
        yield None

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    def schema_state(self) -> SchemaState:
        return SchemaState(not_applicable=True)
