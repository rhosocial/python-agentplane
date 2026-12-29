# apps/console/tests/test_cli.py
"""The command line: options, subcommands, and the fixture rendering path."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.cli import ConsoleCommand, ServeOptions  # noqa: E402


def test_pages_render_writes_every_locale(tmp_path: Path) -> None:
    code = ConsoleCommand().main(["pages", "render", "--out", str(tmp_path)])

    assert code == 0
    assert (tmp_path / "dashboard.en.html").is_file()
    assert (tmp_path / "dashboard.ar.html").is_file()
    assert (tmp_path / "audit.zh-CN.html").is_file()


def test_pages_render_accepts_one_locale(tmp_path: Path) -> None:
    ConsoleCommand().main(["pages", "render", "--out", str(tmp_path), "--locale", "fr"])

    assert {path.name.rsplit(".", 2)[-2] for path in tmp_path.glob("*.html")} == {"fr"}


def test_the_serve_options_are_read_from_serves_own_parser() -> None:
    command = ConsoleCommand()
    args = command.parser().parse_args(
        [
            "serve",
            "--host",
            "0.0.0.0",
            "--port",
            "9000",
            "--ssl-certfile",
            "/run/tls/full-chain.pem",
        ]
    )

    options = ServeOptions.of(args)

    assert (options.host, options.port) == ("0.0.0.0", 9000)
    assert (options.ssl_certfile, options.ssl_keyfile) == ("/run/tls/full-chain.pem", None)


def test_the_serve_options_default_to_the_deployment() -> None:
    args = ConsoleCommand().parser().parse_args(["serve"])

    options = ServeOptions.of(args)

    assert (options.host, options.port) == (None, None)
    assert (options.ssl_certfile, options.ssl_keyfile) == (None, None)


def test_an_unknown_subcommand_is_rejected() -> None:
    with pytest.raises(SystemExit):
        ConsoleCommand().main(["nonsense"])


def test_db_requires_an_action() -> None:
    with pytest.raises(SystemExit):
        ConsoleCommand().main(["db"])
