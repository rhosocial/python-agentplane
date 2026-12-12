# src/rhosocial/agentplane/action/async_.py

"""Async Action base. Never imports ``action/sync.py``."""

from __future__ import annotations

from abc import ABC, abstractmethod

from ..context import ActionContext
from ..views import V


class AsyncAction(ABC):
    """One use case: ``await run(ctx) -> V``, called by an async Controller/Application."""

    @abstractmethod
    async def run(self, ctx: ActionContext) -> V:
        """Execute the action. Must not read protocol types from ``ctx``."""
