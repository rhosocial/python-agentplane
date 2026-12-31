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
from ...errors import AgentplaneError, ErrorFamily, RateLimited
from ...inputs import SchemaProjection, SchemaProjectionError
from ...views import render_view

#: Exit codes decided by the error **class**, consulted before any code string.
#:
#: Rate limiting is the one distinction a code cannot express. An application
#: refuses an over-quota request under a name of its own (``quota_exceeded``),
#: and a script that backs off on 6 must keep getting 6 whatever that name is;
#: the taxonomy already answers "is this a rate limit" by class, so here the
#: class is what answers. Every other distinction belongs in :data:`FAMILY_EXITS`
#: — a class entry is the exception for a number that a family alone cannot
#: place, not a second way to spell a family.
#:
#: Most specific first, like every other table in this framework.
CLASS_EXITS: tuple[tuple[type[BaseException], int], ...] = ((RateLimited, 6),)

#: The numbers this shell has already published, keyed by exact error code.
#: New application codes do not belong here: they are placed by class or by
#: family, which is what keeps a code the framework never heard of from exiting
#: 1 next to a real crash.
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

#: One number per refusal family — the table an application reads to write
#: ``sys.exit`` handling in its own scripts, and the fallback for every code not
#: listed above.
#:
#: ``1`` is reserved for ``internal``: a script that treats 1 as "something
#: broke" must never receive it for a refusal the caller can act on.
#: ``validation`` shares ``2`` with ``argparse``'s own usage errors, so "the
#: command line was wrong" stays one number whichever half of the parse
#: rejected it. ``unavailable`` shares ``7`` between "down" and "too slow", but
#: a rate limit does not exit it: it is placed by class as ``6`` above.
FAMILY_EXITS: dict[ErrorFamily, int] = {
    ErrorFamily.INTERNAL: 1,
    ErrorFamily.VALIDATION: 2,
    ErrorFamily.UNAUTHENTICATED: 3,
    ErrorFamily.UNAUTHORIZED: 3,
    ErrorFamily.NOT_FOUND: 4,
    ErrorFamily.CONFLICT: 5,
    ErrorFamily.UNAVAILABLE: 7,
}


def exit_code(exc: AgentplaneError) -> int:
    """The exit code for *exc*, most specific rule first.

    The precedence is explicit, and each level only answers what the one before
    it cannot:

    1. :data:`CLASS_EXITS` — the class decides an error whose kind has its own
       number. A rate limit is one of those: whatever code an application gives
       its over-quota refusal, a subclass of :class:`RateLimited` exits ``6``.
       This level is checked *first* on purpose: a class rule and an exact code
       that disagreed would leave a retryable refusal spelled as a non-retryable
       one, so the class wins and an app cannot lose ``6`` by naming its own
       code.
    2. :data:`EXIT_CODES` — the numbers this shell already published stay put, so
       no deployed script sees one move (``rate_limited`` is still ``6``,
       ``service_unavailable`` is still ``7``).
    3. :data:`FAMILY_EXITS` — everywhere else the family decides, which is the
       whole point: an app-defined ``plan_hash_mismatch`` exits as the conflict
       (or validation, or precondition) it is, rather than as the crash a bare
       ``1`` means.
    """
    for kind, number in CLASS_EXITS:
        if isinstance(exc, kind):
            return number
    published = EXIT_CODES.get(exc.code)
    if published is not None:
        return published
    return FAMILY_EXITS[exc.family]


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
    """One option per input property, typed where the CLI can type it.

    The CLI expresses scalars; an array or a nested object has no command-line
    shape, so those properties get a text option and the action's own ``Input``
    model answers whatever that text is. This is the CLI's one documented gap
    against the published schema — a nested object is reachable over REST and
    MCP, not from a command line; it is stated rather than papered over with
    JSON-string smuggling.
    """
    if spec.input is None:
        return
    schema = spec.input.protocol_schema()
    projection = SchemaProjection(schema)
    properties = schema.get("properties", {})
    for name, prop in properties.items():
        try:
            kind = projection.kind(prop, path=str(name))
        except SchemaProjectionError:
            # A shape the projection refuses still gets a text option: the CLI
            # has only text to offer, and the input model is what decides.
            kind = "any"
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
    """Report one refusal, in the shape every other surface reports it.

    ``--json`` carries the same object MCP puts in ``structuredContent``: code,
    family, message, details. The family is the one the exit code was derived
    from, so a script can branch on either without decoding the other.
    """
    refusal = exc.refusal()
    if as_json:
        print(
            json.dumps({"error": refusal.to_dict()}, indent=2, ensure_ascii=False),
            file=stream or sys.stderr,
        )
    else:
        print(refusal.sentence(), file=stream or sys.stderr)
