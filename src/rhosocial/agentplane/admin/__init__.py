# src/rhosocial/agentplane/admin/__init__.py

"""``agentplane-admin``: the unified operator entry point.

The neutral part only resolves ``--app module:factory`` and decides which track
the returned object belongs to. Each track then owns its own command
implementation; this module never runs one track's code inside the other.
"""

from __future__ import annotations

import importlib
import sys
from collections.abc import Callable, Sequence
from typing import Any

from .. import __version__
from .command import DEFAULT_HOST, DEFAULT_LOG_LEVEL, DEFAULT_PORT, AdminCommand

_APP_ENV = "AP_APP"


def resolve_app(spec: str) -> Callable[[], Any]:
    """Turn ``"package.module:attribute"`` into a zero-arg Application factory."""
    if ":" not in spec:
        raise SystemExit(f"--app {spec!r} must look like 'package.module:attribute'")
    module_name, _, attr_name = spec.partition(":")
    try:
        module = importlib.import_module(module_name)
        candidate: Any = module if not attr_name else getattr(module, attr_name)
    except (ImportError, AttributeError) as exc:
        raise SystemExit(f"cannot resolve --app {spec!r}: {exc}") from None

    if not callable(candidate):
        raise SystemExit(f"--app {spec!r} does not call into an Application factory")

    def factory() -> Any:
        return candidate()

    return factory


def _track_of(application: Any) -> str:
    """Identify the track without importing either track's module."""
    name = type(application).__name__
    if name == "Application":
        return "sync"
    if name == "AsyncApplication":
        return "async"
    raise SystemExit(f"--app factory returned {name!r}; expected Application or AsyncApplication")


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="agentplane-admin",
        description="Unified entry point for an agentplane application",
    )
    parser.add_argument(
        "--app",
        default=None,
        help="'module:attribute' Application factory",
    )
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("runserver", help="serve the REST shell with the host's dev server")
    serve.add_argument("--host", default=DEFAULT_HOST)
    serve.add_argument("--port", type=int, default=DEFAULT_PORT)
    serve.add_argument("--log-level", default=DEFAULT_LOG_LEVEL)

    sub.add_parser("init_db", help="create absent tables (app lifecycle)")
    sub.add_parser("upgrade", help="move the schema to the running version")

    for name, help_text in (
        ("routes", "print the REST route inventory"),
        ("commands", "print the CLI command inventory"),
        ("tools", "print the MCP tool inventory"),
    ):
        listing = sub.add_parser(name, help=help_text)
        listing.add_argument("--json", action="store_true")

    args = parser.parse_args(list(argv) if argv is not None else None)
    if not args.app:
        parser.error("no --app given")

    command = AdminCommand.from_namespace(args)
    application = resolve_app(args.app)()
    if _track_of(application) == "sync":
        from .sync import run_command

        return run_command(application, command)
    from .async_ import run_command

    return run_command(application, command)


if __name__ == "__main__":
    sys.exit(main())
