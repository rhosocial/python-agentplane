# apps/console/src/rhosocial/agentplane_console/cli.py

"""The console's entry point: connect the identity database, then serve pages.

This is the one place the pieces are wired: settings from the environment, a
PostgreSQL backend for the shared identity database, the org service over it,
and the FastAPI adapter. It is an entry point, so ``main`` exists at module
level; everything it decides is delegated to the objects it constructs.
"""

from __future__ import annotations

import argparse
import dataclasses
import re
from typing import Any

from .fastapi import FastApiConsole
from .settings import ConsoleSettings

_SCHEMA = re.compile(r"^[a-z_][a-z0-9_]*$")


class ConsoleCommand:
    """The ``agentplane-console`` command."""

    def main(self, argv: list[str] | None = None) -> int:
        parser = argparse.ArgumentParser(prog="agentplane-console")
        parser.add_argument("--host", default=None, help="bind address")
        parser.add_argument("--port", type=int, default=None, help="bind port")
        parser.add_argument("--ssl-certfile", default="", help="full-chain PEM")
        parser.add_argument("--ssl-keyfile", default="", help="private key PEM")
        args = parser.parse_args(argv)
        settings = ConsoleSettings.from_env()
        if args.host:
            settings = dataclasses.replace(settings, host=args.host)
        if args.port:
            settings = dataclasses.replace(settings, port=args.port)
        from rhosocial.activerecord.backend.impl.postgres.async_support import run_coroutine

        run_coroutine(
            self.serve(
                settings,
                ssl_certfile=args.ssl_certfile or None,
                ssl_keyfile=args.ssl_keyfile or None,
            )
        )
        return 0

    async def serve(
        self,
        settings: ConsoleSettings,
        *,
        ssl_certfile: str | None = None,
        ssl_keyfile: str | None = None,
    ) -> None:
        import uvicorn

        backend = await self.connect(settings)
        try:
            from .org import UserDirectory

            application = FastApiConsole(settings, directory=UserDirectory(backend)).build()
            server = uvicorn.Server(
                uvicorn.Config(
                    application,
                    host=settings.host,
                    port=settings.port,
                    log_level="info",
                    ssl_certfile=ssl_certfile,
                    ssl_keyfile=ssl_keyfile,
                )
            )
            await server.serve()
        finally:
            await backend.disconnect()

    async def connect(self, settings: ConsoleSettings) -> Any:
        """Open the shared identity database and make sure its schema exists."""
        from rhosocial.activerecord.backend.impl.postgres.backend import (
            AsyncPostgresBackend,
        )
        from rhosocial.activerecord.backend.impl.postgres.config import (
            PostgresConnectionConfig,
        )
        from rhosocial.user.schema import create_all_async

        # Importing the org service also registers the audit model as a DDL
        # source; without it a fresh database would have no audit_log table.
        from .org import UserDirectory  # noqa: F401

        config = PostgresConnectionConfig(
            host=settings.db_host,
            port=settings.db_port,
            username=settings.db_user,
            password=settings.db_password,
            database=settings.db_name,
            sslmode=settings.db_sslmode,
            options=self.startup_options(settings),
        )
        backend = AsyncPostgresBackend(connection_config=config)
        await backend.connect()
        await backend.introspect_and_adapt()
        statement = self.schema_statement(settings.db_schema)
        if statement:
            await backend.execute(statement)
        await create_all_async(backend)
        return backend

    @staticmethod
    def startup_options(settings: ConsoleSettings) -> dict[str, str]:
        """libpq options: UTC, and the identity database's schema first."""
        options = {"timezone": "UTC"}
        if settings.db_schema and settings.db_schema != "public":
            options["search_path"] = f"{settings.db_schema},public"
        return options

    @staticmethod
    def schema_statement(schema: str) -> str | None:
        """``CREATE SCHEMA`` for a validated identifier, or ``None`` for public."""
        name = str(schema or "").strip()
        if not name or name == "public":
            return None
        if not _SCHEMA.match(name):
            raise ValueError(f"not a schema identifier: {name!r}")
        return f'CREATE SCHEMA IF NOT EXISTS "{name}"'


def main(argv: list[str] | None = None) -> int:
    """console_scripts entry point."""
    return ConsoleCommand().main(argv)
