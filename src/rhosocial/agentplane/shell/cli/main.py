# src/rhosocial/agentplane/shell/cli/main.py

"""CLI shell core: command registry, one scope per storage command.

Harvested from the tracker's ``RUNNERS`` + ``_run_with_db`` discipline and
made into a small class so applications declare commands on a shell object
instead of module globals:

* every command is an async function; the shell owns the event loop and
  runs exactly one loop per invocation;
* ``with_storage=True`` wraps the command in one connection scope -- the
  same contract the REST middleware holds: one command, one slot;
* ``--json`` is appended per command (opt-out per command), with
  :func:`json_result` as the emission convention: JSON to stdout, nothing
  else on that stream either way.

Windows/psycopg note: trackers on Windows drive their Postgres backend
through a selector-loop runner. Applications that need it pass
``run_async`` at construction (e.g. activerecord's ``run_coroutine``); the
default is plain ``asyncio.run`` (v0 frozen-surface).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from ...core.container import AppContainer, storage_or_none

Runner = Callable[[argparse.Namespace], Awaitable[int | None]]


@dataclass(frozen=True)
class Command:
    """A declared CLI command."""

    name: str
    help: str
    runner: Runner
    with_storage: bool
    add_json: bool


def json_result(args: argparse.Namespace, payload: Any) -> None:
    """Emit ``payload`` as JSON on stdout when ``--json`` was given.

    Convention: in JSON mode stdout carries only this document (nothing
    human-facing), so pipelines can rely on parsing the whole stream.
    """
    print(json.dumps(payload, indent=2, default=str, ensure_ascii=False))


def human_result(args: argparse.Namespace, text: str) -> None:
    """Emit human-facing text on stdout in either mode.

    Callers of ``json_result`` use this for progress/log lines only, never
    for the payload -- the payload must not mix into a JSON stream.
    """
    print(text)


class CliShell:
    """Assemble and run an application's CLI.

    ``container_factory`` returns a freshly built AppContainer per
    invocation (build is sync, cheap and side-effect-light by contract).
    """

    def __init__(
        self,
        prog: str,
        description: str,
        container_factory: Callable[[], AppContainer],
        *,
        run_async: Callable[[Any], Any] = asyncio.run,
        out: Any = sys.stdout,
        err: Any = sys.stderr,
    ) -> None:
        self._factory = container_factory
        self._run_async = run_async
        self._out = out
        self._err = err
        self._parser = argparse.ArgumentParser(prog=prog, description=description)
        self._sub = self._parser.add_subparsers(dest="command", required=True)
        self._commands: dict[str, Command] = {}

    def command(
        self,
        name: str,
        *,
        help_text: str = "",
        with_storage: bool = False,
        add_json: bool = True,
        configure: Callable[[argparse.ArgumentParser], None] | None = None,
    ) -> Callable[[Runner], Runner]:
        """Declare a command. Example::

        @shell.command("gc", with_storage=True,
                       help_text="prune stale rows",
                       configure=lambda p: p.add_argument("--dry"))
        async def gc(args: argparse.Namespace) -> None: ...
        """

        def decorator(runner: Runner) -> Runner:
            sub = self._sub.add_parser(name, help=help_text)
            if configure is not None:
                configure(sub)
            if add_json:
                try:
                    sub.add_argument(
                        "--json", action="store_true", default=False, help="emit JSON on stdout"
                    )
                except argparse.ArgumentError:
                    pass  # the command maps --json itself; its choice stays
            sub.set_defaults(_runner=runner)
            self._commands[name] = Command(
                name=name,
                help=help_text,
                runner=runner,
                with_storage=with_storage,
                add_json=add_json,
            )
            return runner

        return decorator

    @property
    def commands(self) -> dict[str, Command]:
        """Registered commands; actors and docs render from this."""
        return dict(self._commands)

    def execute(self, argv: Sequence[str] | None = None) -> int:
        """Parse, build the container, run one command. Returns exit code."""
        args = self._parser.parse_args(list(argv) if argv is not None else None)
        runner: Runner = args._runner
        command = self._commands.get(args.command)
        with_storage = bool(command and command.with_storage)
        return int(self._run_async(self._dispatch(runner, args, with_storage)) or 0)

    async def _dispatch(
        self, runner: Runner, args: argparse.Namespace, with_storage: bool
    ) -> int | None:
        container = self._factory()
        storage = storage_or_none(container) if with_storage else None
        if with_storage and storage is None:
            print(
                f"command {args.command!r} requires storage, " "but this app registers none",
                file=self._err,
            )
            return 2
        if storage is not None:
            async with storage.connection():
                return await runner(args)
        return await runner(args)
