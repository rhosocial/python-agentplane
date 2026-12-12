# src/rhosocial/agentplane/core/lifecycle/async_.py

"""Async storage lifecycle. Never imports ``core/lifecycle/sync.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod


class AsyncStorageLifecycle(ABC):
    """Declared by async applications whose storage has tables to manage."""

    @abstractmethod
    async def initialize_storage(self) -> None:
        """Create what is absent, touch what exists. Idempotent."""

    @abstractmethod
    async def upgrade_storage(self) -> None:
        """Bring the store up to the version of the code now running. Idempotent."""
