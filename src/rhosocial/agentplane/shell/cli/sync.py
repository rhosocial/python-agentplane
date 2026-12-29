# src/rhosocial/agentplane/shell/cli/sync.py

"""Sync CLI shell. Never imports ``shell/cli/async_.py``."""

from __future__ import annotations

import sys
from collections.abc import Sequence
from typing import Any, TextIO

from ...application.sync import Application
from ...context import ActionContext
from ...errors import AgentplaneError
from ...inputs import parse_input
from .common import (
    ParsedCommand,
    build_parser,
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
            self._prog, self._description, (mounted.spec for mounted in application.actions)
        )
        return self

    def execute(self, argv: Sequence[str] | None = None) -> int:
        if self._parser is None or self._application is None:
            raise RuntimeError("CLI shell is not mounted on an Application")
        try:
            namespace = self._parser.parse_args(list(argv) if argv is not None else None)
        except SystemExit as exc:
            return int(exc.code or 0)

        command = ParsedCommand.from_namespace(namespace)
        spec = command.spec
        try:
            input_value = (
                parse_input(spec.input, command.raw_input)
                if spec.input is not None
                else command.raw_input
            )
        except AgentplaneError as exc:
            emit_error(self._err, exc, as_json=command.json)
            return exit_code(exc)

        ctx = ActionContext(
            input=input_value,
            credential=command.token,
            transport={"name": "cli", "cli": {"command": command.cli.command}},
        )
        ctx.transport["client_key"] = "cli"
        try:
            result = self._application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            emit_error(self._err, exc, as_json=command.json)
            return exit_code(exc)

        payload = render_payload(result)
        if command.json:
            emit_json(self._out, payload)
        else:
            emit_human(
                self._out,
                command.cli.render(payload) if command.cli.render is not None else payload,
            )
        return 0
