# tests/scenarios/support.py
from __future__ import annotations

from rhosocial.agentplane import (
    AccessConfig,
    ActionSpec,
    CliBinding,
    LoggingConfig,
    Principal,
    RateLimit,
    RestBinding,
    TracingConfig,
    ValidationError,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.security.async_ import (
    AsyncInMemoryRateLimiter,
    AsyncInMemoryUserDirectory,
)
from rhosocial.agentplane.security.sync import InMemoryRateLimiter, InMemoryUserDirectory
from rhosocial.agentplane.surfaces.async_ import arest_surface
from rhosocial.agentplane.surfaces.sync import rest_surface

READ = "runs.runs:read"
ADMIN = "runs.runs:admin"

#: alice: read-only + 2 requests/minute; bob: read+admin, unlimited.
USERS = {
    "alice-read": Principal("alice", frozenset({READ}), rate=RateLimit(2, 60.0)),
    "bob-admin": Principal("bob", frozenset({READ, ADMIN})),
}


class StrictInput:
    def __init__(self, value: str) -> None:
        self.value = value

    @classmethod
    def from_protocol_data(cls, raw: dict) -> StrictInput:
        if "v" not in raw:
            raise ValidationError("v is required", details={"field": "v"})
        return cls(str(raw["v"]))

    @classmethod
    def protocol_schema(cls) -> dict:
        return {
            "type": "object",
            "required": ["v"],
            "properties": {"v": {"type": "string"}},
        }


class ReadAction(Action):
    def run(self, ctx):
        return {"subject": ctx.identity.subject if ctx.identity else None, "echo": ctx.input}


class AdminAction(Action):
    def run(self, ctx):
        return {"ok": True}


class StrictAction(Action):
    def run(self, ctx):
        return {"v": ctx.input.value}


class ItemAction(Action):
    def run(self, ctx):
        return {"item_id": ctx.input["item_id"]}


class AsyncReadAction(AsyncAction):
    async def run(self, ctx):
        return {"subject": ctx.identity.subject if ctx.identity else None, "echo": ctx.input}


class AsyncAdminAction(AsyncAction):
    async def run(self, ctx):
        return {"ok": True}


class AsyncStrictAction(AsyncAction):
    async def run(self, ctx):
        return {"v": ctx.input.value}


class AsyncItemAction(AsyncAction):
    async def run(self, ctx):
        return {"item_id": ctx.input["item_id"]}


def _specs(action_cls, track: str) -> tuple[ActionSpec, ...]:
    read, admin, strict, item = action_cls
    return (
        ActionSpec(
            id="read",
            action=read(),
            track=track,
            scopes=frozenset({READ}),
            rest=RestBinding(path="/data/read", method="POST"),
            cli=CliBinding(command=("read",), help="read data"),
        ),
        ActionSpec(
            id="admin",
            action=admin(),
            track=track,
            scopes=frozenset({ADMIN}),
            rest=RestBinding(path="/data/admin", method="POST"),
            cli=CliBinding(command=("admin",), help="admin action"),
        ),
        ActionSpec(
            id="strict",
            action=strict(),
            track=track,
            input=StrictInput,
            scopes=frozenset({READ}),
            rest=RestBinding(path="/data/strict", method="POST"),
            cli=CliBinding(command=("strict",), help="strict input"),
        ),
        ActionSpec(
            id="item",
            action=item(),
            track=track,
            scopes=frozenset({READ}),
            rest=RestBinding(path="/data/items/{item_id}", method="GET"),
        ),
    )


def sync_application() -> Application:
    surface = rest_surface(
        access=AccessConfig(resolver=InMemoryUserDirectory(USERS), limiter=InMemoryRateLimiter()),
        logging=LoggingConfig(),
        tracing=TracingConfig(),
    )
    return Application(
        title="test-sync",
        settings=None,
        container=Container(),
        actions=tuple(
            MountedAction(spec=spec, surface="rest")
            for spec in _specs((ReadAction, AdminAction, StrictAction, ItemAction), "sync")
        ),
        surfaces={"rest": surface},
    )


def async_application() -> AsyncApplication:
    surface = arest_surface(
        access=AccessConfig(
            resolver=AsyncInMemoryUserDirectory(USERS),
            limiter=AsyncInMemoryRateLimiter(),
        ),
        logging=LoggingConfig(),
        tracing=TracingConfig(),
    )
    return AsyncApplication(
        title="test-async",
        settings=None,
        container=AsyncContainer(),
        actions=tuple(
            AsyncMountedAction(spec=spec, surface="rest")
            for spec in _specs(
                (AsyncReadAction, AsyncAdminAction, AsyncStrictAction, AsyncItemAction),
                "async",
            )
        ),
        surfaces={"rest": surface},
    )
