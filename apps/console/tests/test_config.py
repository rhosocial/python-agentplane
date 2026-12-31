# apps/console/tests/test_config.py
"""The system configuration: the table, the secret codec and the typed store.

The store is exercised against a real PostgreSQL schema instead of a fake,
because the thing being tested is its use of the library's models and the
console's own deployment step. The database is the scenario's, created here and
dropped when the module finishes.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio
from cryptography.fernet import Fernet

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from pydantic_settings import BaseSettings, SettingsConfigDict  # noqa: E402
from rhosocial.activerecord.backend.impl.postgres.backend import (  # noqa: E402
    AsyncPostgresBackend,
)
from rhosocial.agentplane_console.cli import ConsoleCommand  # noqa: E402
from rhosocial.agentplane_console.config import (  # noqa: E402
    AsyncSystemSetting,
    ConfigStore,
    ProviderSettingsSource,
    SecretCodec,
    SecretUnavailableError,
)
from rhosocial.agentplane_console.schema import SchemaProvisioner  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402
from rhosocial.user.audit.models import AsyncAuditLog  # noqa: E402

# The identity models register first: the audit row references ``users``, and
# the schema builder creates tables in registration order.
from rhosocial.user.identity.models import AsyncUser  # noqa: E402, F401
from rhosocial.user.schema import create_all_async, drop_all_async  # noqa: E402

from .support.postgres import (  # noqa: E402
    DDL_OPTIONS,
    identifier,
    scenario,
)


@pytest_asyncio.fixture
async def backend() -> AsyncIterator[Any]:
    """A database with the identity schema and the console's table deployed once."""
    current = scenario()
    admin = current.server_backend()
    await admin.connect()
    try:
        await admin.execute(
            f"DROP DATABASE IF EXISTS {identifier(current.database)} WITH (FORCE)",
            (),
            options=DDL_OPTIONS,
        )
        await admin.execute(
            f"CREATE DATABASE {identifier(current.database)}",
            (),
            options=DDL_OPTIONS,
        )
    finally:
        await admin.disconnect()
    # The schema travels in the connection configuration, as the console's
    # settings do; the identity DDL qualifies its foreign keys with it.
    config = replace(current.config(), default_schema="public")
    storage = current.backend(config)
    await storage.connect()
    await AsyncSystemSetting.configure(config, AsyncPostgresBackend)
    await AsyncUser.configure(config, AsyncPostgresBackend)
    AsyncAuditLog.__backend__ = storage
    await create_all_async(storage, sources=(AsyncUser, AsyncAuditLog), schema="public")
    assert await SchemaProvisioner(storage).provision() is True
    try:
        yield storage
    finally:
        await drop_all_async(storage, sources=(AsyncUser, AsyncAuditLog), schema="public")
        for model in ConfigStore.MODELS:
            model.__backend__ = None
        await storage.disconnect()
        admin = current.server_backend()
        await admin.connect()
        try:
            await admin.execute(
                f"DROP DATABASE IF EXISTS {identifier(current.database)} WITH (FORCE)",
                (),
                options=DDL_OPTIONS,
            )
        finally:
            await admin.disconnect()


def _codec() -> SecretCodec:
    return SecretCodec([Fernet.generate_key().decode("ascii")])


async def test_the_deployment_is_idempotent(backend: Any) -> None:
    """A second deployment writes nothing: the introspector guard decides."""
    assert await SchemaProvisioner(backend).provision() is False

    assert await AsyncSystemSetting.query().count() == 0


async def test_a_value_round_trips_with_its_declared_type(backend: Any) -> None:
    store = ConfigStore(backend)

    changed = await store.update({"port": "8091", "apps": ["https://a.example"]})

    assert changed == 2
    values = await store.load()
    assert values["port"] == 8091
    assert values["apps"] == ("https://a.example",)


async def test_an_unknown_key_is_refused(backend: Any) -> None:
    with pytest.raises(ValueError, match="unknown settings"):
        await ConfigStore(backend).update({"not_a_setting": 1})


async def test_a_wrong_type_is_refused(backend: Any) -> None:
    with pytest.raises(ValueError, match="port"):
        await ConfigStore(backend).update({"port": "not a number"})


async def test_the_master_key_cannot_be_stored(backend: Any) -> None:
    with pytest.raises(ValueError, match="master_key"):
        await ConfigStore(backend).update({"master_key": "abc"})


async def test_a_secret_is_encrypted_at_rest(backend: Any) -> None:
    codec = _codec()
    store = ConfigStore(backend, codec=codec)

    await store.update({}, secrets={"kc_admin_client_secret": "s3cr3t"})

    row = (await AsyncSystemSetting.query().all())[0]
    assert row.secret is not None
    assert "s3cr3t" not in row.secret
    assert row.value is None
    entries = await store.entries()
    assert entries[0].value == "s3cr3t"
    assert entries[0].secret is True
    assert entries[0].display == "***"


async def test_a_secret_needs_a_codec(backend: Any) -> None:
    with pytest.raises(SecretUnavailableError):
        await ConfigStore(backend).update({}, secrets={"kc_admin_client_secret": "x"})


async def test_a_stored_secret_cannot_be_read_without_its_key(backend: Any) -> None:
    await ConfigStore(backend, codec=_codec()).update(
        {}, secrets={"kc_admin_client_secret": "s3cr3t"}
    )

    with pytest.raises(SecretUnavailableError, match="CONSOLE_MASTER_KEY"):
        await ConfigStore(backend).entries()


async def test_a_secret_can_be_removed_without_its_key(backend: Any) -> None:
    await ConfigStore(backend, codec=_codec()).update(
        {}, secrets={"kc_admin_client_secret": "s3cr3t"}
    )

    removed = await ConfigStore(backend).remove(["kc_admin_client_secret"])

    assert removed == 1


async def test_removing_a_key_deletes_it_and_leaves_the_others(backend: Any) -> None:
    store = ConfigStore(backend)
    await store.update({"port": 8091, "host": "0.0.0.0"})

    removed = await store.remove(["port", "port", "missing"])

    assert removed == 1
    assert sorted(await store.load()) == ["host"]


async def test_every_write_is_audited(backend: Any) -> None:
    store = ConfigStore(backend)

    await store.update({"port": 8091})
    await store.remove(["port"])

    rows = await AsyncAuditLog.query().all()
    assert sorted((row.action, row.entity_id) for row in rows) == [
        ("setting.set", "console.port"),
        ("setting.unset", "console.port"),
    ]
    written = next(row for row in rows if row.action == "setting.set")
    assert json.loads(written.after_json) == 8091


async def test_stored_values_override_the_settings(backend: Any) -> None:
    store = ConfigStore(backend)
    await store.update({"port": 8091, "audience": "console"})

    settings = await store.overridden(ConsoleSettings(port=8090))

    assert settings.port == 8091
    assert settings.audience == "console"
    assert settings.host == "127.0.0.1"


async def test_the_namespace_separates_deployments_on_one_database(backend: Any) -> None:
    await ConfigStore(backend, namespace="console").update({"port": 8091})
    other = ConfigStore(backend, namespace="tracker")

    await other.update({"port": 8092})

    assert (await ConfigStore(backend, namespace="console").load())["port"] == 8091
    assert (await other.load())["port"] == 8092


def test_the_command_line_parses_a_batch() -> None:
    args = (
        ConsoleCommand()
        .parser()
        .parse_args(
            ["config", "set", "port=8091", 'apps=["https://a.example"]', "login_url=https://x/auth"]
        )
    )

    assert args.config_action == "set"
    assert ConsoleCommand.parse_pairs(args.pairs) == {
        "port": 8091,
        "apps": ["https://a.example"],
        "login_url": "https://x/auth",
    }


def test_a_pair_that_is_not_key_value_is_refused() -> None:
    with pytest.raises(ValueError):
        ConsoleCommand.parse_pairs(["port"])


def test_config_requires_an_action() -> None:
    with pytest.raises(SystemExit):
        ConsoleCommand().parser().parse_args(["config"])


class _Deployment(BaseSettings):
    """A tiny pydantic-settings model standing in for a deployment's settings."""

    model_config = SettingsConfigDict(extra="forbid")

    port: int = 8090
    login_url: str = ""


async def test_the_pydantic_source_reads_the_table(backend: Any) -> None:
    store = ConfigStore(backend)
    await store.update({"port": 8091, "login_url": "https://x/auth"})

    await store.load()
    source = ProviderSettingsSource(_Deployment, store)

    assert source() == {"port": 8091, "login_url": "https://x/auth"}
    assert source.get_field_value(None, "port") == (8091, "port", False)
    assert _Deployment(**source()).port == 8091


def test_a_settings_file_refines_the_bootstrap(tmp_path: Path, monkeypatch: Any) -> None:
    path = tmp_path / "console.json"
    path.write_text(
        json.dumps({"port": 8091, "audience": "console", "unknown": 1}),
        encoding="utf-8",
    )
    monkeypatch.setenv("CONSOLE_CONFIG_FILE", str(path))

    settings = ConsoleSettings.from_sources()

    assert settings.port == 8091
    assert settings.audience == "console"


def test_without_a_file_the_bootstrap_is_unchanged(monkeypatch: Any) -> None:
    monkeypatch.delenv("CONSOLE_CONFIG_FILE", raising=False)

    assert ConsoleSettings.from_sources() == ConsoleSettings.from_env()
