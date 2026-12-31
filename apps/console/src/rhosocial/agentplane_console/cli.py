# apps/console/src/rhosocial/agentplane_console/cli.py

"""The console's entry point: serve, diagnose, export.

This is the one place the pieces are wired: settings from the environment, the
``ConsoleDatabase`` that assembles the identity database's pooled backend, the
org service over it, and the FastAPI adapter. It is an entry point, so ``main``
exists at module level; everything it decides is delegated to the objects it
constructs.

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


@dataclasses.dataclass(frozen=True)
class ServeOptions:
    """The ``serve`` subcommand's own options, as one typed value.

    ``argparse`` gives each subcommand only its own options, so these exist
    exactly when ``serve`` ran. Reading them here is what keeps the dispatch
    from probing a namespace for options another subcommand would not have.
    """

    host: str | None = None
    port: int | None = None
    ssl_certfile: str | None = None
    ssl_keyfile: str | None = None

    @classmethod
    def of(cls, args: argparse.Namespace) -> ServeOptions:
        """Read the options the ``serve`` parser always defines."""
        return cls(
            host=args.host or None,
            port=args.port,
            ssl_certfile=args.ssl_certfile or None,
            ssl_keyfile=args.ssl_keyfile or None,
        )


class ConsoleCommand:
    """The ``agentplane-console`` command."""

    COMMANDS = frozenset({"serve", "doctor", "db", "apps", "audit", "config", "pages"})

    def main(self, argv: list[str] | None = None) -> int:
        raw = list(argv) if argv is not None else sys.argv[1:]
        # ``serve`` is the default, including when only its options are given;
        # that keeps the deployed command lines (``--host``, ``--ssl-*``) valid.
        if raw and raw[0] in ("-h", "--help"):
            self.parser().parse_args(raw)
        if not raw or raw[0].startswith("-") or raw[0] not in self.COMMANDS:
            raw = ["serve", *raw]
        args = self.parser().parse_args(raw)
        settings = ConsoleSettings.from_sources()
        command = args.command or "serve"
        if command == "serve":
            options = ServeOptions.of(args)
            if options.host:
                settings = dataclasses.replace(settings, host=options.host)
            if options.port:
                settings = dataclasses.replace(settings, port=options.port)
            from rhosocial.activerecord.backend.impl.postgres.async_support import run_coroutine

            run_coroutine(self.serve(settings, options))
            return 0
        from rhosocial.activerecord.backend.impl.postgres.async_support import run_coroutine

        if command == "doctor":
            return run_coroutine(self.doctor(settings))
        if command == "db":
            return run_coroutine(self.db_command(settings, args))
        if command == "config":
            return run_coroutine(self.config_command(settings, args))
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

        db = sub.add_parser("db", help="report or create the console's tables")
        db.add_argument("action", choices=["status", "init"])

        apps = sub.add_parser("apps", help="export the application catalogue")
        apps.add_argument("action", choices=["export"])
        apps.add_argument("--out", default="", help="file to write (default: stdout)")

        audit = sub.add_parser("audit", help="export the audit trail")
        audit.add_argument("action", choices=["export"])
        audit.add_argument("--out", default="", help="file to write (default: stdout)")
        audit.add_argument("--limit", type=int, default=1000, help="rows to export")

        config = sub.add_parser("config", help="manage the system configuration")
        config_sub = config.add_subparsers(dest="config_action", required=True)
        listing = config_sub.add_parser("list", help="every stored setting")
        listing.add_argument("--reveal", action="store_true", help="print secret values")
        listing.add_argument("--json", action="store_true", help="machine-readable output")
        listing.add_argument(
            "--known", action="store_true", help="accepted keys and their defaults, stored or not"
        )
        reading = config_sub.add_parser("get", help="one or more settings")
        reading.add_argument("keys", nargs="+", metavar="KEY")
        reading.add_argument("--reveal", action="store_true", help="print secret values")
        reading.add_argument("--json", action="store_true", help="machine-readable output")
        writing = config_sub.add_parser("set", help="store one or more settings (KEY=VALUE)")
        writing.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
        hiding = config_sub.add_parser("secret", help="store encrypted secrets (KEY=VALUE)")
        hiding.add_argument("pairs", nargs="+", metavar="KEY=VALUE")
        removing = config_sub.add_parser("unset", help="remove one or more settings")
        removing.add_argument("keys", nargs="+", metavar="KEY")

        pages = sub.add_parser("pages", help="render every page from fixtures")
        pages.add_argument("action", choices=["render"])
        pages.add_argument("--out", required=True, help="directory to write into")
        pages.add_argument("--locale", default="all", help="one locale, or 'all'")

        return parser

    async def serve(self, settings: ConsoleSettings, options: ServeOptions) -> None:
        import uvicorn

        from .config import ConfigStore, SecretCodec
        from .database import ConsoleDatabase

        database = ConsoleDatabase(settings)
        async with database.opened():
            try:
                async with database.borrow_backend() as backend:
                    settings = await ConfigStore(
                        backend, codec=SecretCodec.from_environment(settings.master_key)
                    ).overridden(settings)
            except Exception as exc:  # noqa: BLE001 - the bootstrap still serves
                sys.stderr.write(f"system settings not applied: {exc}\n")

            application = FastApiConsole(settings, directory=await database.directory()).build()
            server = uvicorn.Server(
                uvicorn.Config(
                    application,
                    host=settings.host,
                    port=settings.port,
                    log_level="info",
                    ssl_certfile=options.ssl_certfile,
                    ssl_keyfile=options.ssl_keyfile,
                )
            )
            await server.serve()

    async def doctor(self, settings: ConsoleSettings) -> int:
        """Report every dependency; a failure is a line, not an exception."""
        names = ConsoleSettings.environment_names()
        failures = 0
        if settings.issuer and settings.audience:
            self.report("ok", "issuer", settings.issuer)
        else:
            failures += 1
            self.report(
                "fail",
                "issuer",
                f"{names.name('ISSUER')} / {names.name('AUDIENCE')} are not set",
            )
        self.report(
            "ok" if settings.login_url else "warn",
            "login url",
            settings.login_url or "anonymous visitors are refused, not redirected",
        )
        if settings.apps:
            self.report("ok", "apps", ", ".join(settings.apps))
        else:
            self.report(
                "warn",
                "apps",
                f"no application is configured ({names.name('APPS')})",
            )

        from .database import ConsoleDatabase

        try:
            async with ConsoleDatabase(settings).opened() as database:
                counts = await (await database.directory()).table_counts()
            self.report(
                "ok",
                "database",
                ", ".join(f"{name}={value}" for name, value in counts.items()),
            )
        except Exception as exc:  # noqa: BLE001 - doctor reports, never raises
            failures += 1
            self.report("fail", "database", str(exc)[:240])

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

    async def db_command(self, settings: ConsoleSettings, args: Any) -> int:
        """Dispatch one `db` action: status is a report, init is provisioning."""
        if args.action == "init":
            return await self.db_init(settings)
        return await self.db_status(settings)

    async def db_init(self, settings: ConsoleSettings) -> int:
        """Create the console's own table when it is absent.

        The deployment step for the console-owned table; a second run reports
        the table as present and writes nothing.
        """
        from .database import ConsoleDatabase
        from .schema import SchemaProvisioner

        async with ConsoleDatabase(settings).opened() as database:
            async with database.borrow_backend() as backend:
                provisioner = SchemaProvisioner(
                    backend,
                    schema_name=settings.db_schema or None,
                    vendor=settings.db_vendor,
                )
                created = await provisioner.provision()
                table = provisioner.table_name
        state = "created" if created else "present"
        sys.stdout.write(f"{table}={state}\n")
        return 0

    async def db_status(self, settings: ConsoleSettings) -> int:
        """Print the row counts the console would show."""
        from .database import ConsoleDatabase

        async with ConsoleDatabase(settings).opened() as database:
            counts = await (await database.directory()).table_counts()
        for name, value in counts.items():
            sys.stdout.write(f"{name}={value}\n")
        return 0

    async def config_command(self, settings: ConsoleSettings, args: Any) -> int:
        """Dispatch one `config` action over the store."""
        from .config import ConfigStore, SecretCodec
        from .database import ConsoleDatabase

        async with ConsoleDatabase(settings).opened() as database:
            async with database.borrow_backend() as backend:
                store = ConfigStore(
                    backend,
                    codec=SecretCodec.from_environment(settings.master_key),
                )
                try:
                    if args.config_action == "list":
                        if args.known:
                            entries = await store.entries()
                            self.print_known({entry.key for entry in entries})
                            return 0
                        return self.print_entries(
                            await store.entries(), reveal=args.reveal, as_json=args.json
                        )
                    if args.config_action == "get":
                        entries = await store.view(args.keys)
                        missing = sorted(set(args.keys) - {entry.key for entry in entries})
                        self.print_entries(entries, reveal=args.reveal, as_json=args.json)
                        for key in missing:
                            sys.stderr.write(f"not set: {key}\n")
                        return 1 if missing else 0
                    if args.config_action in ("set", "secret"):
                        pairs = self.parse_pairs(args.pairs)
                        if args.config_action == "secret":
                            changed = await store.update({}, secrets=pairs)
                        else:
                            changed = await store.update(pairs)
                        sys.stdout.write(f"stored {changed} setting(s)\n")
                        return 0
                    if args.config_action == "unset":
                        removed = await store.remove(args.keys)
                        sys.stdout.write(f"removed {removed} setting(s)\n")
                        return 0
                except (ValueError, RuntimeError) as exc:
                    sys.stderr.write(f"Error: {exc}\n")
                    return 1
        return 2

    def print_entries(self, entries: Any, *, reveal: bool, as_json: bool) -> int:
        """One line per entry (or one JSON document), secrets masked by default."""
        if as_json:
            import json

            payload = [
                {
                    "key": entry.key,
                    "value": entry.value if (reveal or not entry.secret) else "***",
                    "secret": entry.secret,
                    "updated_at": entry.updated_at,
                    "updated_by": entry.updated_by,
                }
                for entry in entries
            ]
            sys.stdout.write(json.dumps(payload, indent=2, ensure_ascii=False) + "\n")
            return 0
        for entry in entries:
            value = entry.value if (reveal or not entry.secret) else "***"
            sys.stdout.write(f"{entry.key} = {value}\n")
        return 0

    def print_known(self, stored: set[str]) -> None:
        """Every accepted key with its declared default and stored state."""
        import dataclasses

        for field in dataclasses.fields(ConsoleSettings):
            default = field.default if field.default is not dataclasses.MISSING else ""
            mark = "*" if field.name in stored else " "
            sys.stdout.write(f"{mark} {field.name} = {default!r}\n")

    @staticmethod
    def parse_pairs(pairs: list[str]) -> dict[str, Any]:
        """KEY=VALUE arguments, each value read as JSON when it parses as such."""
        import json

        parsed: dict[str, Any] = {}
        for pair in pairs:
            key, separator, raw = pair.partition("=")
            if not separator or not key.strip():
                raise ValueError(f"not a KEY=VALUE pair: {pair!r}")
            try:
                parsed[key.strip()] = json.loads(raw)
            except ValueError:
                parsed[key.strip()] = raw
        return parsed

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
        from .database import ConsoleDatabase

        async with ConsoleDatabase(settings).opened() as database:
            rows = await (await database.directory()).audit_rows(limit=limit)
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
        from .preview import PreviewPages

        preview = PreviewPages()
        languages = [code for code, _label in preview.pages.policy.languages()]
        locales = tuple(languages) if locale == "all" else (locale,)
        written = await preview.render(Path(out), locales=locales)
        sys.stdout.write(f"wrote {len(written)} pages to {out}\n")
        return 0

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
