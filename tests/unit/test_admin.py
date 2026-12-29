# tests/unit/test_admin.py
from __future__ import annotations

import json
import sys
import types

import pytest

from rhosocial.agentplane.admin import main, resolve_app


def _install_module(name: str, **attrs: object) -> None:
    module = types.ModuleType(name)
    for key, value in attrs.items():
        setattr(module, key, value)
    sys.modules[name] = module


def test_resolve_app_requires_module_colon_attribute() -> None:
    with pytest.raises(SystemExit):
        resolve_app("pkg.module")


def test_resolve_app_rejects_unknown_module() -> None:
    with pytest.raises(SystemExit):
        resolve_app("no_such_module_xyz:factory")


def test_the_operator_command_is_read_into_typed_fields() -> None:
    """The tracks read one object, not a namespace with command-specific keys."""
    import argparse

    from rhosocial.agentplane.admin.command import AdminCommand

    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="command", required=True)
    listing = sub.add_parser("routes")
    listing.add_argument("--json", action="store_true")
    serve = sub.add_parser("runserver")
    serve.add_argument("--host", default="10.0.0.1")
    serve.add_argument("--port", type=int, default=9000)
    serve.add_argument("--log-level", default="warning")

    listing_command = AdminCommand.from_namespace(parser.parse_args(["routes", "--json"]))
    assert (listing_command.name, listing_command.json) == ("routes", True)
    assert (listing_command.host, listing_command.port) == ("127.0.0.1", 8000)

    serve_command = AdminCommand.from_namespace(
        parser.parse_args(["runserver", "--host", "0.0.0.0", "--port", "9100"])
    )
    assert (serve_command.host, serve_command.port, serve_command.log_level) == (
        "0.0.0.0",
        9100,
        "warning",
    )
    assert serve_command.json is False


def test_main_requires_app() -> None:
    with pytest.raises(SystemExit):
        main(["routes"])


def test_main_rejects_a_non_application() -> None:
    _install_module("ap_bad_app", factory=lambda: object())
    with pytest.raises(SystemExit) as caught:
        main(["--app", "ap_bad_app:factory", "routes"])
    assert "expected Application or AsyncApplication" in str(caught.value)


def test_routes_listing_is_json(capsys) -> None:
    from ..scenarios.support import sync_application

    _install_module("ap_sync_app", factory=sync_application)
    assert main(["--app", "ap_sync_app:factory", "routes", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {row["id"] for row in rows} == {"read", "admin", "strict", "item"}
    assert all(row["rest"] is not None for row in rows)


def test_commands_listing_excludes_rest_only_actions(capsys) -> None:
    from ..scenarios.support import sync_application

    _install_module("ap_sync_app", factory=sync_application)
    assert main(["--app", "ap_sync_app:factory", "commands", "--json"]) == 0
    rows = json.loads(capsys.readouterr().out)
    assert {row["id"] for row in rows} == {"read", "admin", "strict"}


def test_tools_listing_is_empty_without_mcp_bindings(capsys) -> None:
    from ..scenarios.support import sync_application

    _install_module("ap_sync_app", factory=sync_application)
    assert main(["--app", "ap_sync_app:factory", "tools", "--json"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_init_db_without_storage_is_a_noop(capsys) -> None:
    from ..scenarios.support import sync_application

    _install_module("ap_sync_app", factory=sync_application)
    assert main(["--app", "ap_sync_app:factory", "init_db"]) == 0
    assert "nothing to do" in capsys.readouterr().out


def test_init_db_runs_lifecycle_inside_one_scope(capsys) -> None:
    from rhosocial.agentplane.application.sync import Application, MountedAction
    from rhosocial.agentplane.core.container.sync import Container
    from rhosocial.agentplane.core.lifecycle.sync import StorageLifecycle
    from rhosocial.agentplane.core.storage.base import SchemaState, TablePrefix
    from rhosocial.agentplane.core.storage.sync import StorageModule
    from rhosocial.agentplane.surfaces.sync import bare_surface

    from ..scenarios.support import AdminAction, ItemAction, ReadAction, StrictAction, _specs

    events: list[str] = []

    class _Storage(StorageModule):
        prefix = TablePrefix("t_")

        def connection(self, timeout: float = 2.0):
            from contextlib import contextmanager

            @contextmanager
            def scope():
                events.append("enter")
                try:
                    yield "handle"
                finally:
                    events.append("exit")

            return scope()

        def ping(self, timeout_seconds: float = 2.0) -> bool:
            return True

        def schema_state(self) -> SchemaState:
            return SchemaState()

    class _Lifecycle(StorageLifecycle):
        def initialize_storage(self) -> None:
            events.append("init")

        def upgrade_storage(self) -> None:
            events.append("upgrade")

    container = Container(storage=_Storage()).register_lifecycle(_Lifecycle())
    app = Application(
        title="t",
        settings=None,
        container=container,
        actions=tuple(
            MountedAction(spec=spec, surface="rest")
            for spec in _specs((ReadAction, AdminAction, StrictAction, ItemAction), "sync")
        ),
        surfaces={"rest": bare_surface("rest")},
    )
    _install_module("ap_lifecycle_app", factory=lambda: app)
    assert main(["--app", "ap_lifecycle_app:factory", "init_db"]) == 0
    assert main(["--app", "ap_lifecycle_app:factory", "upgrade"]) == 0
    assert events == ["enter", "init", "exit", "enter", "upgrade", "exit"]


def test_init_db_without_lifecycle_reports_exit_code(capsys) -> None:
    from rhosocial.agentplane.application.sync import Application, MountedAction
    from rhosocial.agentplane.core.container.sync import Container
    from rhosocial.agentplane.core.storage.base import SchemaState, TablePrefix
    from rhosocial.agentplane.core.storage.sync import StorageModule
    from rhosocial.agentplane.surfaces.sync import bare_surface

    from ..scenarios.support import AdminAction, ItemAction, ReadAction, StrictAction, _specs

    class _Storage(StorageModule):
        prefix = TablePrefix("t_")

        def connection(self, timeout: float = 2.0):
            from contextlib import contextmanager

            @contextmanager
            def scope():
                yield None

            return scope()

        def ping(self, timeout_seconds: float = 2.0) -> bool:
            return True

        def schema_state(self) -> SchemaState:
            return SchemaState()

    app = Application(
        title="t",
        settings=None,
        container=Container(storage=_Storage()),
        actions=tuple(
            MountedAction(spec=spec, surface="rest")
            for spec in _specs((ReadAction, AdminAction, StrictAction, ItemAction), "sync")
        ),
        surfaces={"rest": bare_surface("rest")},
    )
    _install_module("ap_no_lifecycle_app", factory=lambda: app)
    assert main(["--app", "ap_no_lifecycle_app:factory", "init_db"]) == 3
    assert "StorageLifecycle" in capsys.readouterr().out
