# apps/console/src/rhosocial/agentplane_console/cli.py

"""The console's entry point: serve, diagnose, export.

This is the one place the pieces are wired: settings from the environment, a
PostgreSQL backend for the shared identity database, the org service over it,
and the FastAPI adapter. It is an entry point, so ``main`` exists at module
level; everything it decides is delegated to the objects it constructs.

The command does not do everyday CRUD. It serves the pages and, when something
is wrong or needs to leave the system, diagnoses and exports.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

from .fastapi import FastApiConsole
from .settings import ConsoleSettings


class ConsoleCommand:
    """The ``agentplane-console`` command."""

    COMMANDS = frozenset({"serve", "doctor", "db", "apps", "audit", "pages"})

    def main(self, argv: list[str] | None = None) -> int:
        raw = list(argv) if argv is not None else sys.argv[1:]
        # ``serve`` is the default, including when only its options are given;
        # that keeps the deployed command lines (``--host``, ``--ssl-*``) valid.
        if raw and raw[0] in ("-h", "--help"):
            self.parser().parse_args(raw)
        if not raw or raw[0].startswith("-") or raw[0] not in self.COMMANDS:
            raw = ["serve", *raw]
        args = self.parser().parse_args(raw)
        settings = ConsoleSettings.from_env()
        command = getattr(args, "command", None) or "serve"
        if command == "serve":
            if getattr(args, "host", None):
                settings = dataclasses.replace(settings, host=args.host)
            if getattr(args, "port", None):
                settings = dataclasses.replace(settings, port=args.port)
            from rhosocial.activerecord.backend.impl.postgres.async_support import run_coroutine

            run_coroutine(
                self.serve(
                    settings,
                    ssl_certfile=getattr(args, "ssl_certfile", "") or None,
                    ssl_keyfile=getattr(args, "ssl_keyfile", "") or None,
                )
            )
            return 0
        from rhosocial.activerecord.backend.impl.postgres.async_support import run_coroutine

        if command == "doctor":
            return run_coroutine(self.doctor(settings))
        if command == "db":
            return run_coroutine(self.db_status(settings))
        if command == "apps":
            return run_coroutine(self.apps_export(settings, out=args.out))
        if command == "audit":
            return run_coroutine(self.audit_export(settings, out=args.out, limit=args.limit))
        if command == "pages":
            return run_coroutine(self.pages_render(out=args.out, locale=args.locale))
        return 2

    def parser(self) -> argparse.ArgumentParser:
        """The command line: one subcommand, each with only its own options."""
        parser = argparse.ArgumentParser(prog="agentplane-console")
        sub = parser.add_subparsers(dest="command")

        serve = sub.add_parser("serve", help="run the web application")
        serve.add_argument("--host", default=None, help="bind address")
        serve.add_argument("--port", type=int, default=None, help="bind port")
        serve.add_argument("--ssl-certfile", default="", help="full-chain PEM")
        serve.add_argument("--ssl-keyfile", default="", help="private key PEM")

        sub.add_parser("doctor", help="check configuration, database, Keycloak and apps")

        db = sub.add_parser("db", help="report what the identity database holds")
        db.add_argument("action", choices=["status"])

        apps = sub.add_parser("apps", help="export the application catalogue")
        apps.add_argument("action", choices=["export"])
        apps.add_argument("--out", default="", help="file to write (default: stdout)")

        audit = sub.add_parser("audit", help="export the audit trail")
        audit.add_argument("action", choices=["export"])
        audit.add_argument("--out", default="", help="file to write (default: stdout)")
        audit.add_argument("--limit", type=int, default=1000, help="rows to export")

        pages = sub.add_parser("pages", help="render every page from fixtures")
        pages.add_argument("action", choices=["render"])
        pages.add_argument("--out", required=True, help="directory to write into")
        pages.add_argument("--locale", default="all", help="one locale, or 'all'")

        return parser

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

    async def doctor(self, settings: ConsoleSettings) -> int:
        """Report every dependency; a failure is a line, not an exception."""
        failures = 0
        if settings.issuer and settings.audience:
            self.report("ok", "issuer", settings.issuer)
        else:
            failures += 1
            self.report("fail", "issuer", "CONSOLE_ISSUER / CONSOLE_AUDIENCE are not set")
        self.report(
            "ok" if settings.login_url else "warn",
            "login url",
            settings.login_url or "anonymous visitors are refused, not redirected",
        )
        if settings.apps:
            self.report("ok", "apps", ", ".join(settings.apps))
        else:
            self.report("warn", "apps", "no application is configured (CONSOLE_APPS)")

        backend = None
        try:
            backend = await self.connect(settings)
            from .org import UserDirectory

            directory = UserDirectory(backend)
            counts = await directory.table_counts()
            self.report(
                "ok",
                "database",
                ", ".join(f"{name}={value}" for name, value in counts.items()),
            )
        except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
            failures += 1
            self.report("fail", "database", str(exc)[:240])
        finally:
            if backend is not None:
                await backend.disconnect()

        if settings.kc_admin_client_id and settings.kc_admin_client_secret:
            try:
                from .identity import KeycloakAdmin

                base, realm = settings.keycloak()
                admin = KeycloakAdmin(
                    base_url=base,
                    realm=realm,
                    client_id=settings.kc_admin_client_id,
                    client_secret=settings.kc_admin_client_secret,
                )
                roles = await admin.roles()
                self.report("ok", "keycloak", f"{realm}: {len(roles)} realm roles")
            except Exception as exc:  # noqa: BLE001
                failures += 1
                self.report("fail", "keycloak", str(exc)[:240])
        else:
            self.report("warn", "keycloak", "account administration is not configured")

        try:
            from .registry import AppRegistry

            registry = AppRegistry(settings.apps, ttl_seconds=settings.cache_seconds)
            for card in await registry.cards():
                if card.error:
                    failures += 1
                    self.report("fail", f"app {card.app_id or card.url}", card.error)
                else:
                    self.report(
                        "ok", f"app {card.app_id or card.url}", f"{card.name} {card.version}"
                    )
        except Exception as exc:  # noqa: BLE001 - a broken catalogue is a report too
            failures += 1
            self.report("fail", "apps", str(exc)[:240])
        return 1 if failures else 0

    async def db_status(self, settings: ConsoleSettings) -> int:
        """Print the row counts the console would show."""
        backend = await self.connect(settings)
        try:
            from .org import UserDirectory

            counts = await UserDirectory(backend).table_counts()
            for name, value in counts.items():
                sys.stdout.write(f"{name}={value}\n")
        finally:
            await backend.disconnect()
        return 0

    async def apps_export(self, settings: ConsoleSettings, *, out: str) -> int:
        """Write the catalogue as JSON, one object per application."""
        from .registry import AppRegistry

        cards = await AppRegistry(settings.apps, ttl_seconds=settings.cache_seconds).cards()
        payload = [
            {
                "url": card.url,
                "id": card.app_id,
                "name": card.name,
                "version": card.version,
                "web": card.web,
                "source": card.source,
                "license": card.license,
                "languages": list(card.languages),
                "permissions": card.permissions,
                "widgets": [widget.id for widget in card.widgets],
                "error": card.error,
            }
            for card in cards
        ]
        self.write(out, json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
        return 0

    async def audit_export(self, settings: ConsoleSettings, *, out: str, limit: int) -> int:
        """Write audit rows as JSON lines, newest first."""
        backend = await self.connect(settings)
        try:
            from .org import UserDirectory

            rows = await UserDirectory(backend).audit_rows(limit=limit)
        finally:
            await backend.disconnect()
        lines = [
            json.dumps(
                {
                    "id": row.id,
                    "at": row.at,
                    "action": row.action,
                    "entity_type": row.entity_type,
                    "entity_id": row.entity_id,
                    "actor_user_id": row.actor_user_id,
                },
                ensure_ascii=False,
            )
            for row in rows
        ]
        self.write(out, "\n".join(lines) + ("\n" if lines else ""))
        return 0

    async def pages_render(self, *, out: str, locale: str) -> int:
        """Render every page from fixtures, for static observation."""
        from .i18n import LANGUAGES
        from .preview import PreviewPages

        locales = tuple(code for code, _label in LANGUAGES) if locale == "all" else (locale,)
        written = await PreviewPages().render(Path(out), locales=locales)
        sys.stdout.write(f"wrote {len(written)} pages to {out}\n")
        return 0

    async def connect(self, settings: ConsoleSettings) -> Any:
        """Open the shared identity database the identity application created."""
        from rhosocial.activerecord.backend.impl.postgres.backend import (
            AsyncPostgresBackend,
        )
        from rhosocial.activerecord.backend.impl.postgres.config import (
            PostgresConnectionConfig,
        )

        from .org import UserDirectory  # noqa: F401  (registers the models)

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
        return backend

    @staticmethod
    def startup_options(settings: ConsoleSettings) -> dict[str, str]:
        """libpq options: UTC, and the identity database's schema first."""
        options = {"timezone": "UTC"}
        if settings.db_schema and settings.db_schema != "public":
            options["search_path"] = f"{settings.db_schema},public"
        return options

    @staticmethod
    def report(level: str, name: str, detail: str) -> None:
        """One doctor line: level, subject, detail."""
        sys.stdout.write(f"{level:<4} {name}: {detail}\n")

    @staticmethod
    def write(out: str, payload: str) -> None:
        """Write to *out* when given, otherwise to standard output."""
        if not out:
            sys.stdout.write(payload)
            return
        target = Path(out)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(payload, encoding="utf-8", newline="\n")


def main(argv: list[str] | None = None) -> int:
    """console_scripts entry point."""
    return ConsoleCommand().main(argv)
