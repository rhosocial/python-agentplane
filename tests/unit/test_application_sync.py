# tests/unit/test_application_sync.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import (
    ActionContext,
    ActionSpec,
    NotFound,
    PermissionDenied,
    Principal,
    ValidationError,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.controller.sync import Controller
from rhosocial.agentplane.surfaces.sync import Surface


class _Read:
    def run(self, ctx):
        return {"subject": ctx.identity.subject if ctx.identity else None}


class _AsyncRead(AsyncAction):
    async def run(self, ctx):
        return "async"


def _spec() -> ActionSpec:
    return ActionSpec(
        id="read",
        action=_Read(),
        track="sync",
        scopes=frozenset({"agentplane.runs:read"}),
    )


def _app(spec: ActionSpec | None = None) -> Application:
    spec = spec or _spec()
    return Application(
        title="test",
        settings=None,
        container=object(),
        actions=(MountedAction(spec=spec, surface="rest"),),
        surfaces={"rest": Surface("rest")},
    )


def test_dispatch_binds_action_and_runs() -> None:
    app = _app()
    ctx = ActionContext(identity=Principal("alice", frozenset({"agentplane.runs:read"})))

    result = app.dispatch("read", ctx)

    assert result == {"subject": "alice"}
    assert ctx.action is not None
    assert ctx.action.id == "read"


def test_unknown_action_is_not_found() -> None:
    with pytest.raises(NotFound):
        _app().dispatch("missing", ActionContext())


def test_unknown_surface_is_validation_error() -> None:
    with pytest.raises(ValidationError):
        _app().dispatch("read", ActionContext(), surface="mcp")


def test_duplicate_ids_rejected() -> None:
    spec = _spec()
    with pytest.raises(ValidationError):
        Application(
            title="test",
            settings=None,
            container=object(),
            actions=(
                MountedAction(spec=spec, surface="rest"),
                MountedAction(spec=spec, surface="rest"),
            ),
            surfaces={"rest": Surface("rest")},
        )


def test_async_action_in_sync_app_rejected() -> None:
    spec = ActionSpec(id="read", action=_AsyncRead(), track="async")
    with pytest.raises(TypeError):
        _app(spec)


def test_coroutine_run_declared_sync_rejected() -> None:
    spec = ActionSpec(id="read", action=_AsyncRead(), track="sync")
    with pytest.raises(TypeError):
        _app(spec)


def test_inventory_is_deterministic() -> None:
    rows = _app().inventory()
    assert rows[0]["id"] == "read"
    assert rows[0]["surface"] == "rest"


def test_controller_requires_surface() -> None:
    spec = _spec()
    controller = Controller()
    controller._actions = (spec,)
    ctx = ActionContext(identity=Principal("alice", frozenset({"agentplane.runs:read"})))

    with pytest.raises(TypeError):
        controller.run("read", ctx)  # type: ignore[call-arg]

    assert controller.run("read", ctx, surface=Surface("rest")) == {"subject": "alice"}


class _BlockingFeature:
    def wrap(self, action, ctx):
        raise PermissionDenied("blocked")

    def observe(self, ctx, outcome) -> None:
        pass


def test_run_unprotected_bypasses_features() -> None:
    spec = _spec()
    controller = Controller()
    controller._actions = (spec,)
    ctx = ActionContext(identity=Principal("alice", frozenset({"agentplane.runs:read"})))
    blocked = Surface("rest", (_BlockingFeature(),))

    with pytest.raises(PermissionDenied):
        controller.run("read", ctx, surface=blocked)

    assert controller.run_unprotected("read", ctx) == {"subject": "alice"}
