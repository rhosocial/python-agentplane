# src/rhosocial/agentplane/core/lifecycle/sync.py

"""Sync storage lifecycle. Never imports ``core/lifecycle/async_.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod


class StorageLifecycle(ABC):
    """Declared by sync applications whose storage has tables to manage.

    Both operations must be safe to run twice. They are the only sanctioned
    path for DDL.
    """

    @abstractmethod
    def initialize_storage(self) -> None:
        """Create what is absent, touch what exists. Idempotent."""

    @abstractmethod
    def upgrade_storage(self) -> None:
        """Bring the store up to the version of the code now running. Idempotent."""
