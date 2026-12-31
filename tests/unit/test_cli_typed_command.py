# tests/unit/test_cli_typed_command.py
"""The CLI shell reads its argparse namespace once, into a typed value.

``argparse`` hands back a ``Namespace`` whose attributes depend on the command
tree. These tests pin the one place that reads it: ``--token`` on the root,
``--json`` and the action spec on every leaf, and one value per input property.
"""

from __future__ import annotations

import io
import json

import pytest

from rhosocial.agentplane import (
    ActionSpec,
    Application,
    CliBinding,
    MountedAction,
)
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.inputs import FieldSpec, mapping_input
from rhosocial.agentplane.shell.cli.common import ParsedCommand, build_parser
from rhosocial.agentplane.shell.cli.sync import CliShell
from rhosocial.agentplane.surfaces.sync import Surface

RunInput = mapping_input(
    "RunInput",
    (FieldSpec("run_id", "integer"), FieldSpec("dry_run", "boolean", default=False)),
)


class _Echo(Action):
    def run(self, ctx):
        return {"ok": True}


def _spec(action, *, credential: str = "none") -> ActionSpec:
    return ActionSpec(
        id="runs.show",
        action=action,
        track="sync",
        credential=credential,
        input=RunInput,
        cli=CliBinding(command=("runs", "show")),
    )


def test_a_parsed_command_reads_token_json_and_the_typed_input() -> None:
    namespace = build_parser("t", "", (_spec(_Echo()),)).parse_args(
        ["--token", "abc", "runs", "show", "--json", "--run-id", "7", "--dry-run"]
    )

    command = ParsedCommand.from_namespace(namespace)

    assert command.token == "abc"
    assert command.json is True
    assert command.raw_input == {"run_id": 7, "dry_run": True}
    assert command.spec.id == "runs.show"


def test_an_omitted_option_is_absent_rather_than_none() -> None:
    namespace = build_parser("t", "", (_spec(_Echo()),)).parse_args(["runs", "show"])

    command = ParsedCommand.from_namespace(namespace)

    assert command.raw_input == {}
    assert command.token is None
    assert command.json is False


def test_the_shell_hands_the_action_the_typed_input_and_the_credential() -> None:
    seen: dict[str, object] = {}

    class _Record(Action):
        def run(self, ctx):
            seen["input"] = ctx.input
            seen["credential"] = ctx.credential
            return {"ok": True}

    spec = _spec(_Record())
    application = Application(
        title="t",
        settings=None,
        container=object(),
        actions=(MountedAction(spec=spec, surface="rest"),),
        surfaces={"rest": Surface("rest")},
    )
    out = io.StringIO()
    shell = CliShell(prog="t", out=out)
    shell.register(application)

    assert shell.execute(["--token", "abc", "runs", "show", "--run-id", "7"]) == 0

    parsed = seen["input"]
    assert isinstance(parsed, RunInput)
    assert parsed.run_id == 7
    assert parsed.dry_run is False
    assert seen["credential"] == "abc"


def test_json_mode_is_read_from_the_parsed_command() -> None:
    application = Application(
        title="t",
        settings=None,
        container=object(),
        actions=(MountedAction(spec=_spec(_Echo()), surface="rest"),),
        surfaces={"rest": Surface("rest")},
    )
    out = io.StringIO()
    shell = CliShell(prog="t", out=out)
    shell.register(application)

    assert shell.execute(["runs", "show", "--json"]) == 0

    assert json.loads(out.getvalue()) == {"ok": True}


def test_the_cli_has_no_shape_for_a_nested_object() -> None:
    """The CLI's documented gap, pinned so it stays stated rather than papered over.

    REST and MCP carry a nested object because the shell hands the parsed body to
    the input model. A command line has only text, so ``--features`` is a text
    option and the input model refuses text for an object field. Nothing
    smuggles a JSON string through: the value reaching the model is the caller's
    string, and the model is what rejects it.
    """
    pytest.importorskip("pydantic")
    from rhosocial.agentplane import ValidationError
    from rhosocial.agentplane.extras.pydantic import PydanticInput

    class _Draft(PydanticInput):
        entity: str

    class _DryRun(PydanticInput):
        features: _Draft | None = None

    spec = ActionSpec(
        id="runs.dry_run",
        action=_Echo(),
        track="sync",
        credential="none",
        input=_DryRun,
        cli=CliBinding(command=("runs", "dry-run")),
    )
    command = ParsedCommand.from_namespace(
        build_parser("t", "", (spec,)).parse_args(["runs", "dry-run", "--features", "{}"])
    )

    assert command.raw_input == {"features": "{}"}
    with pytest.raises(ValidationError):
        _DryRun.from_protocol_data(command.raw_input)
