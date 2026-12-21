# src/rhosocial/agentplane/shell/cli/sync.py

"""Sync CLI shell. Never imports ``shell/cli/async_.py``."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Any, TextIO

from ...application.sync import Application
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


class CliShell:
    def __init__(
        self,
        *,
        prog: str = "agentplane",
        description: str = "",
        out: TextIO | None = None,
        err: TextIO | None = None,
    ) -> None:
        self._prog = prog
        self._description = description
        self._out = out or sys.stdout
        self._err = err or sys.stderr
        self._application: Application | None = None
        self._parser: Any = None

    def register(self, application: Application) -> CliShell:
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
            raise RuntimeError("CLI shell is not mounted on an Application")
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

        ctx = ActionContext(
            input=input_value,
            credential=getattr(args, "token", None),
            transport={"name": "cli", "cli": {"command": spec.cli.command}},
        )
        ctx.transport["client_key"] = "cli"
        try:
            result = self._application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            emit_error(self._err, exc, as_json=as_json)
            return exit_code(exc)

        payload = render_payload(result)
        if as_json:
            emit_json(self._out, payload)
        else:
            render = spec.cli.render if spec.cli is not None else None
            emit_human(self._out, render(payload) if render is not None else payload)
        return 0
