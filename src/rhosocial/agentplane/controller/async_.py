# src/rhosocial/agentplane/controller/async_.py

"""Async Controller: optional grouping host for async Actions.

Never imports ``controller/sync.py``.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable

from ..actions import ActionId, ActionSpec
from ..context import ActionContext
from ..errors import NotFound
from ..surfaces.async_ import AsyncSurface
from ..views import V


def resolve(actions: Iterable[ActionSpec], action_id: ActionId) -> ActionSpec:
    for spec in actions:
        if spec.id == action_id:
            return spec
    raise NotFound(
        f"unknown action {action_id!r}",
        details={"action": action_id},
    )


def require_async(spec: ActionSpec) -> None:
    if spec.track != "async":
        raise TypeError(
            f"action {spec.id!r} is declared track={spec.track!r}; "
            "an async Controller cannot run it"
        )
    if not inspect.iscoroutinefunction(spec.action.run):
        raise TypeError(
            f"action {spec.id!r} is declared async but run() is not a coroutine function"
        )


class AsyncController:
    """Async action group. Subclasses provide ``actions`` in ``__init__``."""

    _actions: tuple[ActionSpec, ...] = ()

    @property
    def actions(self) -> tuple[ActionSpec, ...]:
        return self._actions

    async def run(self, action_id: ActionId, ctx: ActionContext, *, surface: AsyncSurface) -> V:
        """Run through the mandatory AsyncSurface. Unknown action -> NotFound."""
        spec = resolve(self.actions, action_id)
        require_async(spec)
        ctx.bind_action(spec)
        return await surface.invoke(spec.action.run, ctx)

    async def run_unprotected(self, action_id: ActionId, ctx: ActionContext) -> V:
        """Explicit escape hatch for tests/internal use. Adapters must not call it."""
        spec = resolve(self.actions, action_id)
        require_async(spec)
        ctx.bind_action(spec)
        return await spec.action.run(ctx)
