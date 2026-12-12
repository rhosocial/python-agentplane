# src/rhosocial/agentplane/action/sync.py

"""Sync Action base. Never imports ``action/async_.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..context import ActionContext
from ..views import V


class Action(ABC):
    """One use case: ``run(ctx) -> V``, called by a sync Controller/Application."""

    @abstractmethod
    def run(self, ctx: ActionContext) -> V:
        """Execute the action. Must not read protocol types from ``ctx``."""
