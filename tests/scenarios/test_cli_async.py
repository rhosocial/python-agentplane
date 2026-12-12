# tests/scenarios/test_cli_async.py
from __future__ import annotations

import io
import json

from rhosocial.agentplane.shell.cli.async_ import AsyncCliShell

from .support import async_application


def _shell() -> tuple[AsyncCliShell, io.StringIO, io.StringIO]:
    out, err = io.StringIO(), io.StringIO()
    shell = AsyncCliShell(prog="test", out=out, err=err)
    async_application().mount_async_cli(shell)
    return shell, out, err


def test_read_json() -> None:
    shell, out, _ = _shell()
    assert shell.execute(["--token", "alice-read", "read", "--json"]) == 0
    assert json.loads(out.getvalue())["subject"] == "alice"


def test_admin_scope() -> None:
    shell, _, _ = _shell()
    assert shell.execute(["--token", "bob-admin", "admin", "--json"]) == 0
    assert shell.execute(["--token", "alice-read", "admin", "--json"]) == 3


def test_missing_token() -> None:
    shell, _, err = _shell()
    assert shell.execute(["read", "--json"]) == 3
    assert json.loads(err.getvalue())["error"]["code"] == "unauthorized"


def test_input_validation() -> None:
    shell, out, _ = _shell()
    assert shell.execute(["--token", "alice-read", "strict", "--json", "--v", "x"]) == 0
    assert json.loads(out.getvalue())["v"] == "x"

    shell, _, err = _shell()
    assert shell.execute(["--token", "alice-read", "strict", "--json"]) == 2
    assert json.loads(err.getvalue())["error"]["code"] == "validation_error"


def test_rate_limit() -> None:
    shell, _, _ = _shell()
    codes = [shell.execute(["--token", "alice-read", "read", "--json"]) for _ in range(3)]
    assert codes == [0, 0, 6]


def test_unknown_command() -> None:
    shell, _, _ = _shell()
    assert shell.execute(["nope"]) == 2
