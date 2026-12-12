# src/rhosocial/agentplane/core/storage/sync.py

"""Sync storage seam. Never imports ``core/storage/async_.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

from ..connection.sync import DEFAULT_ACQUIRE_TIMEOUT_SECONDS
from .base import SchemaState, TablePrefix


class StorageModule(ABC):
    """What a sync application plugs in for persistence.

    Implementations own drivers, pools and credentials. The framework only knows
    the method shapes: one connection scope, one readiness ping, one schema
    snapshot.
    """

    prefix: TablePrefix

    @abstractmethod
    def connection(
        self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS
    ) -> AbstractContextManager[Any]:
        """Open one connection scope. Acquire happens at ``__enter__``."""

    @abstractmethod
    def ping(self, timeout_seconds: float = 2.0) -> bool:
        """One short round trip answering "can I answer right now"."""

    @abstractmethod
    def schema_state(self) -> SchemaState:
        """Snapshot of missing tables, checked once at startup."""


class NullStorage(StorageModule):
    """The no-database answer: the scope is a no-op, ping is vacuously true."""

    def __init__(self) -> None:
        self.prefix = TablePrefix("")

    @contextmanager
    def connection(self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS) -> Iterator[None]:
        yield None

    def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    def schema_state(self) -> SchemaState:
        return SchemaState(not_applicable=True)
