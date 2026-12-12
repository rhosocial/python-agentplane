# src/rhosocial/agentplane/core/container/async_.py

"""Async composition root. Never imports ``core/container/sync.py``."""

from __future__ import annotations

import inspect
from typing import Any

from ...errors import ValidationError
from ..lifecycle.async_ import AsyncStorageLifecycle
from ..storage.async_ import AsyncNullStorage, AsyncStorageModule
from ..storage.base import SchemaState
from .base import BackendFactory, storage_or_none


class AsyncContainer:
    """Async assembly root: named backends, services, storage, lifecycle."""

    def __init__(
        self,
        settings: Any = None,
        *,
        storage: AsyncStorageModule | None = None,
    ) -> None:
        self.settings = settings
        self.storage: AsyncStorageModule = storage or AsyncNullStorage()
        self._factories: dict[str, BackendFactory] = {}
        self._backends: dict[str, Any] = {}
        self._services: dict[str, Any] = {}
        self._lifecycle: AsyncStorageLifecycle | None = None

    # --- named backends ----------------------------------------------------

    def register_backend(self, name: str, factory: BackendFactory) -> AsyncContainer:
        if name in self._backends or name in self._factories:
            raise ValidationError(f"backend already registered: {name}")
        self._factories[name] = factory
        return self

    async def backend(self, name: str = "default") -> Any:
        if name in self._backends:
            return self._backends[name]
        if name not in self._factories:
            raise KeyError(f"unknown backend: {name}")
        handle = self._factories[name]()
        if inspect.isawaitable(handle):
            handle = await handle
        self._backends[name] = handle
        return handle

    # --- services ----------------------------------------------------------

    def register_service(self, name: str, service: Any) -> AsyncContainer:
        self._services[name] = service
        return self

    def service(self, name: str) -> Any:
        if name not in self._services:
            raise KeyError(f"unknown service: {name}")
        return self._services[name]

    # --- storage / lifecycle ----------------------------------------------

    def real_storage(self) -> AsyncStorageModule | None:
        """The storage seam, or ``None`` when it is the no-database one."""
        return storage_or_none(self.storage)

    def schema_state(self) -> SchemaState:
        return self.storage.schema_state()

    def register_lifecycle(self, lifecycle: AsyncStorageLifecycle) -> AsyncContainer:
        self._lifecycle = lifecycle
        return self

    @property
    def lifecycle(self) -> AsyncStorageLifecycle | None:
        return self._lifecycle

    # --- process lifecycle -------------------------------------------------

    async def init(self) -> AsyncContainer:
        """Materialize every registered backend once."""
        for name in list(self._factories):
            await self.backend(name)
        return self

    async def close(self) -> None:
        """Close every materialized backend; safe to call twice."""
        for handle in list(self._backends.values()):
            closer = getattr(handle, "aclose", None) or getattr(handle, "close", None)
            if closer is None:
                continue
            result = closer()
            if inspect.isawaitable(result):
                await result
        self._backends.clear()
