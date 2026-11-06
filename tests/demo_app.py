# tests/demo_app.py
"""A complete mini Service-MVC-App, assembled only with framework pieces.

This is the demo/test double the extraction gate asks for: guard rules and
shell behavior are verified against a real application shape (container,
storage, identity, REST routes, CLI command) rather than against mocks of
the framework itself. It is deliberately small; the point is the wiring,
not the domain."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import Request

from rhosocial.agentplane.core.container import AppContainer
from rhosocial.agentplane.core.settings import load_dotenv, settings_from_env
from rhosocial.agentplane.modules.storage import NullStorage
from rhosocial.agentplane.security.identity import FixedTokenIdentity
from rhosocial.agentplane.security.scopes import requires_scope

DEMO_TOKEN = "demo-token"


@dataclass
class DemoSettings:
    """What this demo reads from the environment (DEMO_* variables)."""

    api_key: str = ""
    greeting: str = "hello"


class DemoContainer(AppContainer):
    """The assembled demo application: settings + storage + identity + V."""

    title = "demo-service"

    def __init__(self, settings: DemoSettings) -> None:
        self.settings = settings
        self.storage = NullStorage()
        self.identity = FixedTokenIdentity(
            settings.api_key, scopes=frozenset({"demo.hi:read", "demo.hi:write"})
        )

    @classmethod
    def build(cls) -> DemoContainer:
        load_dotenv()
        return cls(settings_from_env(DemoSettings, "DEMO"))

    def configure_rest(self, app: Any) -> None:
        @app.get("/hi")
        @requires_scope("demo.hi:read")
        async def hi(request: Request) -> dict[str, str]:
            return {"message": self.settings.greeting}

        @app.get("/admin/hint")
        @requires_scope("demo.admin:write")
        async def admin_hint(request: Request) -> dict[str, str]:
            return {"message": "admin corner"}

        @app.get("/boom")
        async def boom(request: Request) -> dict[str, str]:
            raise RuntimeError("boom")


def demo_factory() -> DemoContainer:
    """Callable for ``agentplane-admin --app tests.demo_app:demo_factory``."""
    return DemoContainer.build()
