# src/rhosocial/agentplane/core/container/sync.py

"""Sync composition root. Never imports ``core/container/async_.py``.

The container owns backend handles, services and the storage seam; it does not
implement connection binding. Connection binding belongs to the backend, and
the *scope* belongs to ``core.connection``.
"""

from __future__ import annotations

from typing import Any

from ...errors import ValidationError
from ..lifecycle.sync import StorageLifecycle
from ..storage.base import SchemaState
from ..storage.sync import NullStorage, StorageModule
from .base import BackendFactory, storage_or_none


class Container:
    """Sync assembly root: named backends, services, storage, lifecycle."""

    def __init__(self, settings: Any = None, *, storage: StorageModule | None = None) -> None:
        self.settings = settings
        self.storage: StorageModule = storage or NullStorage()
        self._factories: dict[str, BackendFactory] = {}
        self._backends: dict[str, Any] = {}
        self._services: dict[str, Any] = {}
        self._lifecycle: StorageLifecycle | None = None

    # --- named backends ----------------------------------------------------

    def register_backend(self, name: str, factory: BackendFactory) -> Container:
        if name in self._backends or name in self._factories:
            raise ValidationError(f"backend already registered: {name}")
        self._factories[name] = factory
        return self

    def backend(self, name: str = "default") -> Any:
        if name in self._backends:
            return self._backends[name]
        if name not in self._factories:
            raise KeyError(f"unknown backend: {name}")
        self._backends[name] = self._factories[name]()
        return self._backends[name]

    # --- services ----------------------------------------------------------

    def register_service(self, name: str, service: Any) -> Container:
        self._services[name] = service
        return self

    def service(self, name: str) -> Any:
        if name not in self._services:
            raise KeyError(f"unknown service: {name}")
        return self._services[name]

    # --- storage / lifecycle ----------------------------------------------

    def real_storage(self) -> StorageModule | None:
        """The storage seam, or ``None`` when it is the no-database one."""
        return storage_or_none(self.storage)

    def schema_state(self) -> SchemaState:
        return self.storage.schema_state()

    def register_lifecycle(self, lifecycle: StorageLifecycle) -> Container:
        self._lifecycle = lifecycle
        return self

    @property
    def lifecycle(self) -> StorageLifecycle | None:
        return self._lifecycle

    # --- process lifecycle -------------------------------------------------

    def init(self) -> Container:
        """Materialize every registered backend once."""
        for name in list(self._factories):
            self.backend(name)
        return self

    def close(self) -> None:
        """Close every materialized backend; safe to call twice."""
        for handle in list(self._backends.values()):
            closer = getattr(handle, "close", None)
            if closer is not None:
                closer()
        self._backends.clear()
