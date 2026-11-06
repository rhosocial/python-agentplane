# tests/test_cli_shell.py
"""CLI shell: registry, --json convention, scope-per-storage-command."""

from __future__ import annotations

import json

import pytest

from rhosocial.agentplane.shell.cli.main import CliShell, json_result
from tests.demo_app import DEMO_TOKEN, DemoContainer, DemoSettings


def _shell(touched: list[str]) -> CliShell:
    def factory() -> DemoContainer:
        return DemoContainer(DemoSettings(api_key=DEMO_TOKEN))

    shell = CliShell("democli", "demo", factory)

    @shell.command("hi", configure=lambda p: p.add_argument("payload"))
    async def hi(args) -> None:
        touched.append(args.payload)
        if args.json:
            json_result(args, {"message": args.payload})

    @shell.command("wants-db", with_storage=True)
    async def wants_db(args) -> None:
        touched.append("db")

    return shell


def test_plain_command_runs_and_exits_zero(capsys) -> None:
    touched: list[str] = []
    assert _shell(touched).execute(["hi", "world"]) == 0
    assert touched == ["world"]


def test_json_flag_emits_parseable_document(capsys) -> None:
    touched: list[str] = []
    out = _shell(touched).execute(["hi", "world", "--json"])
    assert out == 0
    document = json.loads(capsys.readouterr().out)
    assert document == {"message": "world"}


def test_storage_command_without_storage_answers_two() -> None:
    touched: list[str] = []
    # Demo registers NullStorage: a storage command must refuse, not lie.
    assert _shell(touched).execute(["wants-db"]) == 2
    assert touched == []


def test_unknown_command_is_usage_error() -> None:
    touched: list[str] = []
    with pytest.raises(SystemExit):
        _shell(touched).execute(["nope"])


def test_execute_minus_json_frequency() -> None:
    # --json in non-JSON mode is harmless: payload prints human-side only.
    touched: list[str] = []
    assert _shell(touched).execute(["hi", "x", "--json"]) == 0
