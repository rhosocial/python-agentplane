# src/rhosocial/agentplane/admin/sync.py

"""Sync operator commands. Never imports ``admin/async_.py``."""

from __future__ import annotations

import sys
from typing import Any

from ..shell.cli.common import emit_human, emit_json


def run_command(application: Any, args: Any) -> int:
    command = args.command
    if command == "runserver":
        from flask import Flask

        app = Flask(__name__)
        application.mount_rest(app)
        app.run(host=args.host, port=args.port)
        return 0

    if command in {"init_db", "upgrade"}:
        return _run_lifecycle(application, command)

    protocol = {"routes": "rest", "commands": "cli", "tools": "mcp"}[command]
    rows = application.inventory(protocol)
    if getattr(args, "json", False):
        emit_json(sys.stdout, rows)
    else:
        for row in rows:
            emit_human(sys.stdout, _render_row(row, protocol))
    return 0


def _run_lifecycle(application: Any, command: str) -> int:
    storage = application.container.real_storage()
    if storage is None:
        emit_human(sys.stdout, "this application registers no real storage; nothing to do")
        return 0
    lifecycle = application.container.lifecycle
    if lifecycle is None:
        emit_human(
            sys.stdout,
            "application declares no StorageLifecycle; call "
            "Container.register_lifecycle() to enable init_db/upgrade",
        )
        return 3

    step = lifecycle.initialize_storage if command == "init_db" else lifecycle.upgrade_storage
    with storage.connection():
        step()
    return 0


def _render_row(row: dict[str, Any], protocol: str) -> str:
    if protocol == "rest":
        rest = row["rest"]
        return f"{rest['method']:<7} {rest['path']:<40} {row['id']}"
    if protocol == "cli":
        return f"{' '.join(row['cli']['command']):<40} {row['id']}"
    return f"{row['mcp']['tool']:<40} {row['id']}"
