# src/rhosocial/agentplane/admin.py

"""``agentplane-admin``: the unified entry point (裁定 2 of the extraction plan).

v0 delivers only the commands the tracker verified:
``runserver`` (serve the REST shell), ``init_db`` / ``upgrade`` (run the
application's StorageLifecycle inside one connection scope) and ``routes``
(print the auto-generated route inventory). Generators (startproject /
startapp) are deliberately absent -- the first one is derived from the
python-user app after U1, not designed in the abstract.

The application is addressed by ``--app`` ``"package.module:attribute"``
(export or attribute), falling back to ``AP_APP`` in the environment. The
attribute must be a callable returning an already-built
:class:`~rhosocial.agentplane.core.container.AppContainer` -- factories over
globals: two admin invocations must not share state."""

from __future__ import annotations

import argparse
import asyncio
import importlib
import os
import sys
from collections.abc import Awaitable, Callable, Coroutine, Sequence
from typing import Any

from . import __version__
from .core.container import AppContainer, storage_or_none
from .core.lifecycle import StorageLifecycle
from .shell.cli.main import json_result
from .shell.rest.app import create_app

_APP_ENV = "AP_APP"


def resolve_app(spec: str) -> Callable[[], AppContainer]:
    """Turn ``"package.module:attribute"`` into a zero-arg container factory."""
    if ":" not in spec:
        raise SystemExit(f"--app {spec!r} must look like 'package.module:attribute'")
    module_name, _, attr_name = spec.partition(":")
    try:
        module = importlib.import_module(module_name)
        candidate: Any = module if not attr_name else getattr(module, attr_name)
    except (ImportError, AttributeError) as exc:
        raise SystemExit(f"cannot resolve --app {spec!r}: {exc}") from None
    if isinstance(candidate, AppContainer):
        return lambda: candidate
    if not callable(candidate):
        raise SystemExit(f"--app {spec!r} does not call into a container factory")

    def factory() -> AppContainer:
        container = candidate()
        if not isinstance(container, AppContainer):
            raise SystemExit(f"--app {spec!r} factory did not return an AppContainer")
        return container

    return factory


def _fiber(coro: Coroutine[Any, Any, Any]) -> Any:
    return asyncio.run(coro)


def _run_lifecycle(
    container: AppContainer, step: Callable[[StorageLifecycle], Awaitable[None]]
) -> int:
    storage = storage_or_none(container)
    if storage is None:
        print("this application registers no real storage; nothing to do")
        return 0
    lifecycle = container.lifecycle
    if lifecycle is None:
        print(
            "application declares no StorageLifecycle; implement "
            "AppContainer.lifecycle to enable init_db/upgrade"
        )
        return 3

    async def _with_scope() -> None:
        async with storage.connection():
            await step(lifecycle)

    _fiber(_with_scope())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="agentplane-admin",
        description="Unified entry point for an agentplane application",
    )
    parser.add_argument(
        "--app",
        default=os.environ.get(_APP_ENV),
        help=f"'module:attribute' container factory (default: ${_APP_ENV})",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("runserver", help="serve the REST shell")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8000)
    serve.add_argument("--log-level", default="info")

    sub.add_parser("init_db", help="create absent tables (app lifecycle)")
    sub.add_parser("upgrade", help="move the schema to the running version")

    routes = sub.add_parser("routes", help="print the REST route inventory")
    routes.add_argument("--json", action="store_true")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.app:
        parser.error(f"no --app given and ${_APP_ENV} is unset")

    factory = resolve_app(args.app)

    if args.command == "runserver":
        import uvicorn

        container = factory()
        app = create_app(container)
        uvicorn.run(app, host=args.host, port=args.port, log_level=args.log_level)
        return 0
    if args.command == "init_db":
        return _run_lifecycle(factory(), lambda lc: lc.initialize_storage())
    if args.command == "upgrade":
        return _run_lifecycle(factory(), lambda lc: lc.upgrade_storage())
    if args.command == "routes":
        app = create_app(factory())
        inventory = _route_inventory(app)
        if args.json:
            json_result(args, inventory)
        else:
            for row in inventory:
                print(f"{row['methods']:<12} {row['path']:<40} {row['name']}")
        return 0
    parser.error(f"unknown command {args.command!r}")


def _route_inventory(app: Any) -> list[dict[str, Any]]:
    from .shell.rest.app import route_inventory

    return route_inventory(app)


if __name__ == "__main__":
    sys.exit(main())
