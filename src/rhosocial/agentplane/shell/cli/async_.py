# src/rhosocial/agentplane/shell/cli/async_.py

"""Async CLI shell. Never imports ``shell/cli/sync.py``.

``asyncio.run`` is this async track's own event-loop entry, not a cross-track
bridge: it drives an AsyncApplication only.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import Callable, Sequence
from typing import Any, TextIO

from ...application.async_ import AsyncApplication
from ...context import ActionContext
from ...errors import AgentplaneError, UnsupportedSurface
from ...inputs import parse_input
from .common import (
    build_parser,
    collect_input,
    emit_error,
    emit_human,
    emit_json,
    exit_code,
    render_payload,
)


class AsyncCliShell:
    def __init__(
        self,
        *,
        prog: str = "agentplane",
        description: str = "",
        out: TextIO | None = None,
        err: TextIO | None = None,
        run_async: Callable[[Any], Any] = asyncio.run,
    ) -> None:
        self._prog = prog
        self._description = description
        self._out = out or sys.stdout
        self._err = err or sys.stderr
        self._run_async = run_async
        self._application: AsyncApplication | None = None
        self._parser: Any = None

    def register(self, application: AsyncApplication) -> AsyncCliShell:
        self._application = application
        self._parser = build_parser(
            self._prog,
            self._description,
            (mounted.spec for mounted in application.actions),
            manifest=application.surface_manifest(),
        )
        return self

    def execute(self, argv: Sequence[str] | None = None) -> int:
        if self._parser is None or self._application is None:
            raise RuntimeError("CLI shell is not mounted on an AsyncApplication")
        try:
            args = self._parser.parse_args(list(argv) if argv is not None else None)
        except SystemExit as exc:
            return int(exc.code or 0)

        spec = args._agentplane_spec
        as_json = bool(getattr(args, "json", False))
        if getattr(args, "_agentplane_stub", False):
            unsupported = UnsupportedSurface(spec.id, "cli")
            emit_error(self._err, unsupported, as_json=as_json)
            return exit_code(unsupported)
        raw = collect_input(spec, args)
        try:
            input_value = parse_input(spec.input, raw) if spec.input is not None else raw
        except AgentplaneError as exc:
            emit_error(self._err, exc, as_json=as_json)
            return exit_code(exc)

        return int(self._run_async(self._dispatch(spec, args, input_value)) or 0)

    async def _dispatch(self, spec: Any, args: Any, input_value: Any) -> int:
        ctx = ActionContext(
            input=input_value,
            credential=getattr(args, "token", None),
            transport={"name": "cli", "cli": {"command": spec.cli.command}},
        )
        ctx.transport["client_key"] = "cli"
        try:
            result = await self._application.dispatch(spec.id, ctx)  # type: ignore[union-attr]
        except AgentplaneError as exc:
            emit_error(self._err, exc, as_json=bool(getattr(args, "json", False)))
            return exit_code(exc)

        payload = render_payload(result)
        if getattr(args, "json", False):
            emit_json(self._out, payload)
        else:
            render = spec.cli.render if spec.cli is not None else None
            emit_human(self._out, render(payload) if render is not None else payload)
        return 0
