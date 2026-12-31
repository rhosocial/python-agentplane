# apps/console/tests/test_snapshot.py

"""The control plane's directory snapshot: shape, cursor and its route.

The first half drives the real schema (as ``test_org.py`` does) because the
snapshot is a join across users, identities, roles, groups, memberships and the
tombstone log. The second half checks the HTTP surface only, with a fake
directory, so an adapter mistake is not hidden behind database fixtures.
"""

from __future__ import annotations

import asyncio
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import pytest_asyncio
from fastapi.testclient import TestClient

_CONSOLE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_CONSOLE_SRC) not in sys.path:
    sys.path.insert(0, str(_CONSOLE_SRC))

from rhosocial.activerecord.backend.impl.sqlite.backend import (  # noqa: E402
    AsyncSQLiteBackend,
)
from rhosocial.activerecord.backend.impl.sqlite.config import (  # noqa: E402
    SQLiteConnectionConfig,
)
from rhosocial.agentplane_console.access import ConsolePermissions  # noqa: E402
from rhosocial.agentplane_console.fastapi import FastApiConsole  # noqa: E402
from rhosocial.agentplane_console.org import UserDirectory  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402
from rhosocial.user.integration.directory import (  # noqa: E402
    DirectoryDeletion,
    DirectoryGroup,
    DirectoryMembership,
    DirectorySnapshot,
    DirectoryUser,
)
from rhosocial.user.models.identity.federation import AsyncExternalIdentity  # noqa: E402
from rhosocial.user.models.identity.models import AsyncUser  # noqa: E402
from rhosocial.user.models.impl.postgres.schema import (
    create_all_async,
    drop_all_async,
)  # noqa: E402
from rhosocial.user.models.integration.tombstones import (  # noqa: E402
    AsyncDirectoryDeletionRow,
)
from rhosocial.user.models.rbac.groups import (  # noqa: E402
    AsyncGroup,
    AsyncGroupRole,
    AsyncUserGroup,
)
from rhosocial.user.models.rbac.models import (  # noqa: E402
    AsyncPermission,
    AsyncRole,
    AsyncUserRole,
)

from rhosocial.agentplane.security.base import Principal  # noqa: E402
from rhosocial.agentplane.security.csrf.base import CsrfConfig  # noqa: E402


@pytest_asyncio.fixture
async def backend(tmp_path: Path) -> AsyncIterator[Any]:
    """A SQLite database carrying the identity schema, models bound to it."""
    config = SQLiteConnectionConfig(database=str(tmp_path / "snapshot.db"))
    await AsyncUser.configure(config, AsyncSQLiteBackend)
    storage = AsyncUser.backend()
    for model in UserDirectory.MODELS:
        model.__backend__ = storage
    await create_all_async(storage)
    try:
        yield storage
    finally:
        await drop_all_async(storage)
        for model in UserDirectory.MODELS:
            model.__backend__ = None
        await storage.disconnect()


@pytest_asyncio.fixture
async def seeded(backend: Any) -> dict[str, int]:
    """One linked account, one without an identity, a role, a group, a tombstone."""
    alice = AsyncUser()
    await alice.save()
    bob = AsyncUser()
    await bob.save()

    await AsyncExternalIdentity(
        user_id=alice.id, provider="keycloak", subject="subject-alice", display_name="Alice"
    ).save()

    admin = AsyncRole(name="admin")
    await admin.save()
    await AsyncUserRole(user_id=alice.id, role_id=admin.id).save()

    read = AsyncPermission(name="user.users:read", resource="user.users", action="read")
    await read.save()

    platform = AsyncGroup(name="platform")
    await platform.save()
    await AsyncGroupRole(group_id=platform.id, role_id=admin.id).save()
    await AsyncUserGroup(group_id=platform.id, user_id=alice.id).save()

    await AsyncDirectoryDeletionRow.record("user", "999")

    return {"alice": alice.id, "bob": bob.id, "admin": admin.id, "platform": platform.id}


async def test_the_snapshot_describes_the_whole_directory(
    backend: Any, seeded: dict[str, int]
) -> None:
    snapshot = await UserDirectory(backend).snapshot()

    assert snapshot.full is True
    assert [
        (row.user_id, row.provider, row.subject, row.display_name, row.status, row.roles)
        for row in snapshot.users
    ] == [
        (seeded["alice"], "keycloak", "subject-alice", "Alice", "active", ("admin",)),
        (seeded["bob"], "", "", "", "active", ()),
    ]
    assert snapshot.groups == (DirectoryGroup(seeded["platform"], "platform", None, ("admin",)),)
    assert snapshot.memberships == (DirectoryMembership(seeded["platform"], seeded["alice"]),)
    assert [(row.name, row.resource, row.action, row.effect) for row in snapshot.permissions] == [
        ("user.users:read", "user.users", "read", "allow")
    ]
    assert [(row.entity_type, row.entity_id) for row in snapshot.deletions] == [("user", "999")]
    assert snapshot.deletions[0].occurred_at.endswith("+00:00")
    assert snapshot.version > 0


async def test_the_snapshot_is_json_ready(backend: Any, seeded: dict[str, int]) -> None:
    payload = (await UserDirectory(backend).snapshot()).to_dict()

    assert set(payload) == {
        "version",
        "full",
        "users",
        "groups",
        "memberships",
        "permissions",
        "deletions",
    }
    assert payload["full"] is True
    assert payload["users"][0]["roles"] == ["admin"]
    assert payload["deletions"][0]["entity_id"] == "999"


async def test_since_narrows_only_the_tombstones(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)

    first = await directory.snapshot()
    later = await directory.snapshot(since=first.version)

    assert later.full is False
    assert later.deletions == ()
    assert later.users == first.users
    assert later.groups == first.groups
    assert later.version == first.version


async def test_a_new_tombstone_appears_after_its_version(
    backend: Any, seeded: dict[str, int]
) -> None:
    directory = UserDirectory(backend)
    first = await directory.snapshot()

    await asyncio.sleep(0.01)
    await AsyncDirectoryDeletionRow.record("group", "777")
    second = await directory.snapshot(since=first.version)

    assert [row.entity_id for row in second.deletions] == ["777"]
    assert second.version > first.version


async def test_a_new_grant_moves_the_version_forward(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)
    first = await directory.snapshot()

    await asyncio.sleep(0.01)
    assert await directory.assign(seeded["bob"], "admin") is True
    second = await directory.snapshot(since=first.version)

    assert second.version > first.version
    assert {row.user_id for row in second.users} == {seeded["alice"], seeded["bob"]}


# --- the HTTP surface ------------------------------------------------------


class _SnapshotDirectory:
    """A directory that answers one fixed snapshot and records the cursor."""

    def __init__(self) -> None:
        self.requested: list[int] = []
        self.snapshot_value = DirectorySnapshot(
            version=1_700_000_000_000_000,
            full=False,
            users=(DirectoryUser(1, "subject-1", "keycloak", "Alice", "active", ("admin",)),),
            groups=(DirectoryGroup(1, "platform", None, ("admin",)),),
            memberships=(DirectoryMembership(1, 1),),
            deletions=(DirectoryDeletion("user", "2", "2026-12-18T09:00:00+00:00"),),
        )

    async def snapshot(self, since: int = 0) -> DirectorySnapshot:
        self.requested.append(since)
        return self.snapshot_value


def _client(scopes: str = "") -> tuple[TestClient, _SnapshotDirectory]:
    directory = _SnapshotDirectory()

    async def resolver(request: Any) -> Principal | None:
        value = request.headers.get("x-scopes", scopes)
        if not value:
            return None
        return Principal("machine", frozenset(value.split(",")), claims={})

    application = FastApiConsole(
        ConsoleSettings(admin_scope="console.admin:admin", admin_role="console-admin"),
        directory=directory,
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()
    return TestClient(application), directory


def test_the_snapshot_route_answers_without_a_token_as_401() -> None:
    client, _directory = _client()

    assert client.get("/internal/directory/v1/snapshot").status_code == 401


def test_the_snapshot_route_needs_its_own_scope() -> None:
    client, _directory = _client(ConsolePermissions.USERS_READ)

    assert client.get("/internal/directory/v1/snapshot").status_code == 403


def test_an_administrator_holds_the_directory_scope() -> None:
    client, _directory = _client(ConsolePermissions.ADMIN)

    assert client.get("/internal/directory/v1/snapshot").status_code == 200


def test_the_snapshot_route_returns_the_contract() -> None:
    client, directory = _client(ConsolePermissions.DIRECTORY_READ)

    response = client.get("/internal/directory/v1/snapshot", params={"since": 123})

    assert response.status_code == 200
    assert directory.requested == [123]
    body = response.json()
    assert body["version"] == 1_700_000_000_000_000
    assert body["users"][0]["subject"] == "subject-1"
    assert body["deletions"][0]["entity_id"] == "2"


def test_full_asks_for_the_snapshot_from_the_beginning() -> None:
    client, directory = _client(ConsolePermissions.DIRECTORY_READ)

    response = client.get("/internal/directory/v1/snapshot", params={"since": 123, "full": "true"})

    assert response.status_code == 200
    assert directory.requested == [0]


def _static_client(token: str) -> tuple[TestClient, _SnapshotDirectory]:
    directory = _SnapshotDirectory()

    async def resolver(request: Any) -> Principal | None:
        return None

    application = FastApiConsole(
        ConsoleSettings(directory_token=token),
        directory=directory,
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()
    return TestClient(application), directory


def test_the_static_directory_token_is_accepted() -> None:
    client, directory = _static_client("shared-secret")

    response = client.get(
        "/internal/directory/v1/snapshot",
        headers={"Authorization": "Bearer shared-secret"},
    )

    assert response.status_code == 200
    assert directory.requested == [0]


def test_a_wrong_static_directory_token_is_refused() -> None:
    client, _directory = _static_client("shared-secret")

    response = client.get(
        "/internal/directory/v1/snapshot",
        headers={"Authorization": "Bearer not-the-token"},
    )

    assert response.status_code == 401
