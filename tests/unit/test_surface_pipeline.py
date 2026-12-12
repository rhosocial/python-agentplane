# tests/unit/test_surface_pipeline.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import ActionContext, NotFound
from rhosocial.agentplane.surfaces.async_ import AsyncSurface
from rhosocial.agentplane.surfaces.sync import Surface


class _Recorder:
    def __init__(self, name: str, log: list[tuple]) -> None:
        self.name = name
        self.log = log

    def wrap(self, action, ctx):
        self.log.append(("enter", self.name))
        try:
            return action(ctx)
        finally:
            self.log.append(("exit", self.name))

    def observe(self, ctx, outcome) -> None:
        self.log.append(("observe", self.name, outcome.code))


def test_feature_order_is_outermost_first() -> None:
    log: list[tuple] = []
    surface = Surface("rest", (_Recorder("outer", log), _Recorder("inner", log)))

    def action(ctx):
        return "value"

    result = surface.invoke(action, ActionContext())

    assert result == "value"
    assert log == [
        ("enter", "outer"),
        ("enter", "inner"),
        ("exit", "inner"),
        ("exit", "outer"),
        ("observe", "outer", "ok"),
        ("observe", "inner", "ok"),
    ]


def test_error_is_observed_then_reraised() -> None:
    log: list[tuple] = []
    surface = Surface("rest", (_Recorder("outer", log), _Recorder("inner", log)))

    def action(ctx):
        raise NotFound("gone")

    with pytest.raises(NotFound):
        surface.invoke(action, ActionContext())

    observed = [entry for entry in log if entry[0] == "observe"]
    assert observed == [
        ("observe", "outer", "not_found"),
        ("observe", "inner", "not_found"),
    ]


class _BrokenObserver(_Recorder):
    def observe(self, ctx, outcome) -> None:
        raise RuntimeError("sink down")


def test_broken_observer_does_not_mask_business_error() -> None:
    surface = Surface("rest", (_BrokenObserver("outer", []),))

    def action(ctx):
        raise NotFound("gone")

    with pytest.raises(NotFound):
        surface.invoke(action, ActionContext())


class _AsyncRecorder:
    def __init__(self, name: str, log: list[tuple]) -> None:
        self.name = name
        self.log = log

    async def wrap(self, action, ctx):
        self.log.append(("enter", self.name))
        try:
            return await action(ctx)
        finally:
            self.log.append(("exit", self.name))

    async def observe(self, ctx, outcome) -> None:
        self.log.append(("observe", self.name, outcome.code))


async def test_async_feature_order_is_outermost_first() -> None:
    log: list[tuple] = []
    surface = AsyncSurface("rest", (_AsyncRecorder("outer", log), _AsyncRecorder("inner", log)))

    async def action(ctx):
        return "value"

    result = await surface.invoke(action, ActionContext())

    assert result == "value"
    assert log == [
        ("enter", "outer"),
        ("enter", "inner"),
        ("exit", "inner"),
        ("exit", "outer"),
        ("observe", "outer", "ok"),
        ("observe", "inner", "ok"),
    ]
