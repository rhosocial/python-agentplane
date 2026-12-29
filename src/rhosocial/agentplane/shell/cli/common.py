# src/rhosocial/agentplane/shell/cli/common.py

"""Track-neutral CLI helpers: parser tree, input collection, output, exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, TextIO

from ...actions import ActionSpec, CliBinding
from ...errors import AgentplaneError
from ...inputs import schema_type
from ...views import render_view

EXIT_CODES: dict[str, int] = {
    "ok": 0,
    "internal_error": 1,
    "validation_error": 2,
    "unauthorized": 3,
    "forbidden": 3,
    "not_found": 4,
    "duplicate_resource": 5,
    "conflict": 5,
    "rate_limited": 6,
    "service_unavailable": 7,
}


def exit_code(exc: AgentplaneError) -> int:
    return EXIT_CODES.get(exc.code, 1)


def build_parser(
    prog: str,
    description: str,
    actions: Iterable[ActionSpec],
) -> argparse.ArgumentParser:
    """Build the command tree from ``spec.cli``; actions without a binding are skipped."""
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--token", default=None, help="bearer credential")
    root = parser.add_subparsers(dest="_command", required=True)
    branches: dict[tuple[str, ...], Any] = {(): root}

    for spec in actions:
        if "cli" not in spec.surfaces or spec.cli is None:
            continue
        path = tuple(spec.cli.command)
        parent_path: tuple[str, ...] = ()
        for part in path[:-1]:
            next_path = parent_path + (part,)
            if next_path not in branches:
                branch = branches[parent_path].add_parser(part)
                branches[next_path] = branch.add_subparsers(
                    dest="_sub_" + "_".join(next_path), required=True
                )
            parent_path = next_path
        leaf = branches[parent_path].add_parser(
            path[-1], help=spec.cli.help or spec.summary or spec.id
        )
        leaf.set_defaults(_agentplane_spec=spec)
        _add_input_args(leaf, spec)
        leaf.add_argument("--json", action="store_true", default=False, help="emit JSON on stdout")
    return parser


def _add_input_args(parser: argparse.ArgumentParser, spec: ActionSpec) -> None:
    if spec.input is None:
        return
    schema = spec.input.protocol_schema()
    properties = schema.get("properties", {})
    for name, prop in properties.items():
        kind = schema_type(prop)
        # ``run_id`` is addressed as ``--run-id``; argparse stores it back
        # under ``run_id``, which is the key ``ParsedCommand`` reads.
        option = f"--{name.replace('_', '-')}"
        if kind == "boolean":
            parser.add_argument(option, action="store_true", default=None)
        elif kind in {"integer", "number"}:
            parser.add_argument(
                option,
                type=int if kind == "integer" else float,
                default=None,
            )
        else:
            parser.add_argument(option, default=None)


@dataclass(frozen=True)
class ParsedCommand:
    """One parsed CLI invocation, read from ``argparse`` exactly once.

    ``argparse`` hands back a ``Namespace`` whose attributes the command tree
    decided; a shell that probes it with ``getattr`` is guessing at its own
    parser. This value object is the single reader. The tree built by
    :func:`build_parser` guarantees ``--token`` on the root and ``--json``, the
    action spec and one option per input property on every leaf, so the reads
    below are contract, not guesses.

    ``raw_input`` stays a mapping because it is the protocol boundary: the
    spec's own ``InputModel`` validates it before an Action sees it.
    """

    spec: ActionSpec
    cli: CliBinding
    json: bool
    token: str | None
    raw_input: dict[str, Any]

    @classmethod
    def from_namespace(cls, namespace: argparse.Namespace) -> ParsedCommand:
        """Read one parsed leaf command into typed fields."""
        spec: ActionSpec = namespace._agentplane_spec
        binding = spec.cli
        if binding is None:
            raise TypeError(f"action {spec.id!r} has no CLI binding")
        values = vars(namespace)
        raw: dict[str, Any] = {}
        if spec.input is not None:
            for name in spec.input.protocol_schema().get("properties", {}):
                value = values[name]
                if value is not None:
                    raw[name] = value
        token = values["token"]
        return cls(
            spec=spec,
            cli=binding,
            json=bool(values["json"]),
            token=None if token is None else str(token),
            raw_input=raw,
        )


def render_payload(view: Any) -> Any:
    payload = render_view(view)
    if payload is None:
        return None
    if isinstance(payload, (dict, list)):
        return payload
    return {"data": payload}


def emit_json(stream: TextIO, payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str, ensure_ascii=False), file=stream or sys.stdout)


def emit_human(stream: TextIO, payload: Any) -> None:
    print(str(payload), file=stream or sys.stdout)


def emit_error(stream: TextIO, exc: AgentplaneError, *, as_json: bool) -> None:
    if as_json:
        print(
            json.dumps({"error": exc.as_dict()}, indent=2, ensure_ascii=False),
            file=stream or sys.stderr,
        )
    else:
        print(f"{exc.code}: {exc}", file=stream or sys.stderr)
