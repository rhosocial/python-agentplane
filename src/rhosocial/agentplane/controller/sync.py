# src/rhosocial/agentplane/controller/sync.py

"""Sync Controller: optional grouping host for sync Actions.

Never imports ``controller/async_.py``. Actions are standalone ``Action``
objects declared through ``ActionSpec``; there is no ``action_`` convention and
no reflection-based discovery.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable

from ..actions import ActionId, ActionSpec
from ..context import ActionContext
from ..errors import NotFound
from ..surfaces.sync import Surface
from ..views import V


def resolve(actions: Iterable[ActionSpec], action_id: ActionId) -> ActionSpec:
    for spec in actions:
        if spec.id == action_id:
            return spec
    raise NotFound(
        f"unknown action {action_id!r}",
        details={"action": action_id},
    )


def require_sync(spec: ActionSpec) -> None:
    if spec.track != "sync":
        raise TypeError(
            f"action {spec.id!r} is declared track={spec.track!r}; "
            "a sync Controller cannot run it"
        )
    if inspect.iscoroutinefunction(spec.action.run):
        raise TypeError(f"action {spec.id!r} is declared sync but run() is a coroutine function")


class Controller:
    """Sync action group. Subclasses provide ``actions`` in ``__init__``."""

    _actions: tuple[ActionSpec, ...] = ()

    @property
    def actions(self) -> tuple[ActionSpec, ...]:
        return self._actions

    def run(self, action_id: ActionId, ctx: ActionContext, *, surface: Surface) -> V:
        """Run through the mandatory Surface. Unknown action -> NotFound."""
        spec = resolve(self.actions, action_id)
        require_sync(spec)
        ctx.bind_action(spec)
        return surface.invoke(spec.action.run, ctx)

    def run_unprotected(self, action_id: ActionId, ctx: ActionContext) -> V:
        """Explicit escape hatch for tests/internal use. Adapters must not call it."""
        spec = resolve(self.actions, action_id)
        require_sync(spec)
        ctx.bind_action(spec)
        return spec.action.run(ctx)
