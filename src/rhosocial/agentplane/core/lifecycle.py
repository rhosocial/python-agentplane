# src/rhosocial/agentplane/core/lifecycle.py

"""Storage lifecycle: init and upgrade as named, idempotent steps.

The tracker's verified answer to "how do tables come to exist": an explicit
command (``agentplane-admin init_db`` / ``upgrade``) executed by an operator,
never an import-time side effect and never a request-path migration. The
framework holds the protocol; the application owns the statements
(v0 frozen-surface).
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class StorageLifecycle(ABC):
    """Declared by applications whose storage has tables to manage.

    Both operations must be safe to run twice. They are the *only* sanctioned
    path for DDL; anything a request path does to the schema while serving is
    a violation of the separation the guard rules look for.
    """

    @abstractmethod
    async def initialize_storage(self) -> None:
        """Create what is absent, touch what exists. Idempotent."""

    @abstractmethod
    async def upgrade_storage(self) -> None:
        """Move schema (and seed/reference data) to the current shape.

        Semantic: bring the store up to *the version of the code now
        running*, which may be identical to the previous step. Idempotent.
        """
