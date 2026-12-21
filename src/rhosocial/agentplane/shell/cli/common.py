# src/rhosocial/agentplane/shell/cli/common.py

"""Track-neutral CLI helpers: parser tree, input collection, output, exit codes."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable
from typing import Any, TextIO

from ...actions import ActionSpec
from ...errors import AgentplaneError, ValidationError
from ...inputs import schema_type
from ...surfaces.contract import SurfaceManifest, manifest_for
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
    "unsupported_surface": 8,
}


def exit_code(exc: AgentplaneError) -> int:
    return EXIT_CODES.get(exc.code, 1)


def build_parser(
    prog: str,
    description: str,
    actions: Iterable[ActionSpec],
    manifest: SurfaceManifest | None = None,
) -> argparse.ArgumentParser:
    """Build the command tree from the surface manifest.

    A bound action gets its ``spec.cli`` command; an action reachable on
    another surface but not bound to CLI gets the reserved stub command
    (``unsupported <token>``) so the call reports ``unsupported_surface``
    instead of "invalid choice".
    """
    specs = tuple(actions)
    manifest = manifest or manifest_for(specs)
    parser = argparse.ArgumentParser(prog=prog, description=description)
    parser.add_argument("--token", default=None, help="bearer credential")
    root = parser.add_subparsers(dest="_command", required=True)
    branches: dict[tuple[str, ...], Any] = {(): root}
    seen: set[tuple[str, ...]] = set()

    for spec in specs:
        contract = manifest.action(spec.id)
        if contract is None:
            continue
        binding = contract.binding("cli")
        if binding is None:
            continue
        path = tuple(binding.name)
        if path in seen:
            raise ValidationError(
                f"duplicate CLI command {' '.join(path)!r}",
                details={"command": list(path), "action": spec.id},
            )
        seen.add(path)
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
            path[-1], help=spec.cli.help if spec.cli is not None else spec.summary or spec.id
        )
        leaf.set_defaults(_agentplane_spec=spec, _agentplane_stub=binding.stub)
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
        # under ``run_id``, which is the key ``collect_input`` reads.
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


def collect_input(spec: ActionSpec, args: argparse.Namespace) -> dict[str, Any]:
    if spec.input is None:
        return {}
    schema = spec.input.protocol_schema()
    raw: dict[str, Any] = {}
    for name in schema.get("properties", {}):
        value = getattr(args, name, None)
        if value is not None:
            raw[name] = value
    return raw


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
