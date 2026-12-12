# tests/unit/test_cli_render.py
"""CLI human rendering is per action; JSON output is always the raw payload."""

from __future__ import annotations

import io
import json

from rhosocial.agentplane import ActionSpec, AsyncApplication, AsyncMountedAction, CliBinding
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.shell.cli.async_ import AsyncCliShell
from rhosocial.agentplane.surfaces.async_ import abare_surface


class _Echo(AsyncAction):
    async def run(self, ctx):
        return {"a": 1, "b": "two"}


def _shell() -> tuple[AsyncCliShell, io.StringIO]:
    out = io.StringIO()
    spec = ActionSpec(
        id="show",
        action=_Echo(),
        track="async",
        credential="none",
        surfaces=frozenset({"cli"}),
        cli=CliBinding(command=("show",), render=lambda payload: f"a={payload['a']}"),
    )
    application = AsyncApplication(
        title="cli",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="command"),),
        surfaces={"command": abare_surface("command")},
    )
    shell = AsyncCliShell(prog="test", out=out)
    application.mount_async_cli(shell)
    return shell, out


def test_human_mode_uses_the_action_renderer() -> None:
    shell, out = _shell()
    assert shell.execute(["show"]) == 0
    assert out.getvalue().strip() == "a=1"


def test_json_mode_ignores_the_renderer() -> None:
    shell, out = _shell()
    assert shell.execute(["show", "--json"]) == 0
    assert json.loads(out.getvalue()) == {"a": 1, "b": "two"}
