# tests/unit/test_application_async.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import ActionContext, ActionSpec, NotFound, Principal
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.controller.async_ import AsyncController
from rhosocial.agentplane.surfaces.async_ import AsyncSurface


class _AsyncRead(AsyncAction):
    async def run(self, ctx):
        return {"subject": ctx.identity.subject if ctx.identity else None}


class _SyncRead:
    def run(self, ctx):
        return "sync"


def _spec() -> ActionSpec:
    return ActionSpec(
        id="read",
        action=_AsyncRead(),
        track="async",
        scopes=frozenset({"agentplane.runs:read"}),
    )


def _app(spec: ActionSpec | None = None) -> AsyncApplication:
    spec = spec or _spec()
    return AsyncApplication(
        title="test",
        settings=None,
        container=object(),
        actions=(AsyncMountedAction(spec=spec, surface="rest"),),
        surfaces={"rest": AsyncSurface("rest")},
    )


async def test_dispatch_binds_action_and_runs() -> None:
    app = _app()
    ctx = ActionContext(identity=Principal("alice", frozenset({"agentplane.runs:read"})))

    result = await app.dispatch("read", ctx)

    assert result == {"subject": "alice"}
    assert ctx.action is not None
    assert ctx.action.id == "read"


async def test_unknown_action_is_not_found() -> None:
    with pytest.raises(NotFound):
        await _app().dispatch("missing", ActionContext())


def test_sync_action_in_async_app_rejected() -> None:
    spec = ActionSpec(id="read", action=_SyncRead(), track="sync")
    with pytest.raises(TypeError):
        _app(spec)


def test_sync_run_declared_async_rejected() -> None:
    spec = ActionSpec(id="read", action=_SyncRead(), track="async")
    with pytest.raises(TypeError):
        _app(spec)


async def test_async_controller_requires_surface() -> None:
    spec = _spec()
    controller = AsyncController()
    controller._actions = (spec,)
    ctx = ActionContext(identity=Principal("alice", frozenset({"agentplane.runs:read"})))

    with pytest.raises(TypeError):
        await controller.run("read", ctx)  # type: ignore[call-arg]

    assert await controller.run("read", ctx, surface=AsyncSurface("rest")) == {"subject": "alice"}
