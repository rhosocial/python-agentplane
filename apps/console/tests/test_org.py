# apps/console/tests/test_org.py

"""The console's organisation service, against a real SQLite schema.

The console is deployed beside the identity database and reads it directly, so
the service is exercised against the library's own schema rather than a fake.
The console is a separate distribution that the framework's virtual environment
does not install, hence the source root on ``sys.path``.
"""

from __future__ import annotations

import json
import sys
from collections.abc import AsyncIterator
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

_CONSOLE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_CONSOLE_SRC) not in sys.path:
    sys.path.insert(0, str(_CONSOLE_SRC))

from rhosocial.activerecord.backend.impl.sqlite.backend import (  # noqa: E402
    AsyncSQLiteBackend,
)
from rhosocial.activerecord.backend.impl.sqlite.config import (  # noqa: E402
    SQLiteConnectionConfig,
)
from rhosocial.agentplane_console.org import (  # noqa: E402
    AuditRow,
    GroupRow,
    IdentityView,
    MemberRow,
    PermissionRow,
    RoleRow,
    UserDirectory,
    UserRow,
)
from rhosocial.user.models.audit.models import AsyncAuditLog  # noqa: E402
from rhosocial.user.models.identity.federation import AsyncExternalIdentity  # noqa: E402
from rhosocial.user.models.identity.models import AsyncUser  # noqa: E402
from rhosocial.user.models.impl.postgres.schema import (
    create_all_async,
    drop_all_async,
)  # noqa: E402
from rhosocial.user.models.rbac.groups import (  # noqa: E402
    AsyncGroup,
    AsyncGroupRole,
    AsyncUserGroup,
)
from rhosocial.user.models.rbac.models import (  # noqa: E402
    AsyncPermission,
    AsyncRole,
    AsyncRolePermission,
    AsyncUserRole,
)


@pytest_asyncio.fixture
async def backend(tmp_path: Path) -> AsyncIterator[Any]:
    """A SQLite database carrying the identity schema, models bound to it."""
    config = SQLiteConnectionConfig(database=str(tmp_path / "console.db"))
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
    """Two accounts with one external identity each, two roles, one grant."""
    alice = AsyncUser()
    await alice.save()
    bob = AsyncUser()
    await bob.save()

    await AsyncExternalIdentity(
        user_id=alice.id, provider="keycloak", subject="subject-alice", display_name="Alice"
    ).save()
    await AsyncExternalIdentity(
        user_id=bob.id, provider="keycloak", subject="subject-bob", display_name="Bob"
    ).save()

    admin = AsyncRole(name="admin", description="administrator")
    await admin.save()
    viewer = AsyncRole(name="viewer")
    await viewer.save()

    read = AsyncPermission(name="user.users:read", resource="user.users", action="read")
    await read.save()
    write = AsyncPermission(name="user.users:write", resource="user.users", action="write")
    await write.save()

    await AsyncRolePermission(role_id=admin.id, permission_id=read.id).save()
    await AsyncRolePermission(role_id=admin.id, permission_id=write.id).save()
    await AsyncRolePermission(role_id=viewer.id, permission_id=read.id).save()
    await AsyncUserRole(user_id=alice.id, role_id=admin.id).save()

    return {
        "alice": alice.id,
        "bob": bob.id,
        "admin": admin.id,
        "viewer": viewer.id,
    }


async def test_users_carry_their_identities_and_roles(backend: Any, seeded: dict[str, int]) -> None:
    rows = await UserDirectory(backend).users()

    assert all(isinstance(row, UserRow) for row in rows)
    assert [row.id for row in rows] == [seeded["alice"], seeded["bob"]]
    alice, bob = rows
    assert alice.identities == (IdentityView("keycloak", "subject-alice", "Alice"),)
    assert alice.roles == ("admin",)
    assert bob.identities == (IdentityView("keycloak", "subject-bob", "Bob"),)
    assert bob.roles == ()


async def test_roles_count_their_permissions_and_members(
    backend: Any, seeded: dict[str, int]
) -> None:
    rows = await UserDirectory(backend).roles()

    assert all(isinstance(row, RoleRow) for row in rows)
    assert [row.name for row in rows] == ["admin", "viewer"]
    admin, viewer = rows
    assert (admin.id, admin.description, admin.permissions, admin.members) == (
        seeded["admin"],
        "administrator",
        2,
        1,
    )
    assert (viewer.id, viewer.description, viewer.permissions, viewer.members) == (
        seeded["viewer"],
        "",
        1,
        0,
    )


async def test_counts_match_the_seeded_schema(backend: Any, seeded: dict[str, int]) -> None:
    counts = await UserDirectory(backend).counts()

    assert counts == {"users": 2, "roles": 2, "permissions": 2}


async def test_assign_grants_once(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)

    assert await directory.assign(seeded["bob"], "viewer") is True
    assert await directory.assign(seeded["bob"], "viewer") is False

    bob = (await directory.users())[1]
    assert bob.roles == ("viewer",)
    viewer = (await directory.roles())[1]
    assert viewer.members == 1


async def test_revoke_withdraws_once(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)

    assert await directory.revoke(seeded["alice"], "admin") is True
    assert await directory.revoke(seeded["alice"], "admin") is False

    alice = (await directory.users())[0]
    assert alice.roles == ()
    admin = (await directory.roles())[0]
    assert admin.members == 0


async def test_unknown_user_or_role_changes_nothing(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)
    unknown_user = max(seeded.values()) + 1

    assert await directory.assign(unknown_user, "viewer") is False
    assert await directory.assign(seeded["bob"], "absent") is False
    assert await directory.revoke(unknown_user, "admin") is False
    assert await directory.revoke(seeded["alice"], "absent") is False

    assert await directory.counts() == {"users": 2, "roles": 2, "permissions": 2}
    assert (await directory.users())[1].roles == ()
    assert (await directory.roles())[0].members == 1


async def test_a_call_restores_the_models_binding(backend: Any, seeded: dict[str, int]) -> None:
    for model in UserDirectory.MODELS:
        model.__backend__ = None
    try:
        await UserDirectory(backend).counts()
        restored = [model.__backend__ for model in UserDirectory.MODELS]
    finally:
        for model in UserDirectory.MODELS:
            model.__backend__ = backend

    assert restored == [None] * len(UserDirectory.MODELS)


async def test_assign_then_audit_records_the_actor(backend: Any, seeded: dict[str, int]) -> None:
    directory = UserDirectory(backend)

    assert await directory.assign(seeded["bob"], "viewer") is True
    await directory.audit(
        actor_subject="subject-alice",
        action="granted",
        entity_type="user_role",
        entity_id=str(seeded["bob"]),
        after={"role": "viewer"},
    )

    rows = await AsyncAuditLog.query().all()
    assert len(rows) == 1
    row = rows[0]
    assert (row.action, row.entity_type, row.entity_id) == (
        "granted",
        "user_role",
        str(seeded["bob"]),
    )
    assert row.actor_user_id == seeded["alice"]
    assert json.loads(row.after_json or "null") == {"role": "viewer"}


async def test_audit_with_an_unknown_actor_stores_no_account(
    backend: Any, seeded: dict[str, int]
) -> None:
    await UserDirectory(backend).audit(
        actor_subject="subject-absent",
        action="created",
        entity_type="user",
        entity_id="999",
    )

    rows = await AsyncAuditLog.query().all()
    assert len(rows) == 1
    assert rows[0].actor_user_id is None
    assert rows[0].entity_id == "999"


async def test_a_failing_audit_write_lands_in_the_fallback(
    backend: Any,
    seeded: dict[str, int],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def refuse(**_kwargs: Any) -> None:
        raise RuntimeError("the audit store is unavailable")

    monkeypatch.setattr(AsyncAuditLog, "record", classmethod(refuse))

    path = tmp_path / "audit" / "fallback.jsonl"
    await UserDirectory(backend).audit(
        actor_subject="subject-alice",
        action="revoked",
        entity_type="user_role",
        entity_id=str(seeded["alice"]),
        before={"role": "admin"},
        fallback_path=str(path),
    )

    assert await AsyncAuditLog.query().count() == 0
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["actor_subject"] == "subject-alice"
    assert entry["action"] == "revoked"
    assert entry["entity_type"] == "user_role"
    assert entry["entity_id"] == str(seeded["alice"])
    assert entry["before"] == {"role": "admin"}
    assert entry["after"] is None
    assert datetime.fromisoformat(entry["occurred_at"]).tzinfo is not None


async def test_groups_report_their_members_and_roles(backend: Any, seeded: dict[str, int]) -> None:
    platform = AsyncGroup(name="platform")
    await platform.save()
    await AsyncGroup(name="ops", parent_id=platform.id).save()
    await AsyncUserGroup(group_id=platform.id, user_id=seeded["alice"]).save()
    await AsyncGroupRole(group_id=platform.id, role_id=seeded["admin"]).save()

    directory = UserDirectory(backend)
    rows = await directory.groups()

    assert [isinstance(row, GroupRow) for row in rows] == [True, True]
    assert [row.name for row in rows] == ["ops", "platform"]
    ops, top = rows
    assert (ops.parent, ops.members, ops.roles) == ("platform", 0, 0)
    assert (top.parent, top.members, top.roles) == ("", 1, 1)

    members = await directory.group_members(top.id)
    assert members == (MemberRow(user_id=seeded["alice"], label="Alice"),)


async def test_membership_changes_once_in_each_direction(
    backend: Any, seeded: dict[str, int]
) -> None:
    group = AsyncGroup(name="platform")
    await group.save()
    directory = UserDirectory(backend)

    assert await directory.add_member(group.id, seeded["bob"]) is True
    assert await directory.add_member(group.id, seeded["bob"]) is False
    assert await directory.remove_member(group.id, seeded["bob"]) is True
    assert await directory.remove_member(group.id, seeded["bob"]) is False
    assert await directory.add_member(9999, seeded["bob"]) is False


async def test_permissions_report_how_many_roles_grant_them(
    backend: Any, seeded: dict[str, int]
) -> None:
    rows = await UserDirectory(backend).permissions()

    assert [isinstance(row, PermissionRow) for row in rows] == [True, True]
    assert [(row.name, row.resource, row.action, row.roles) for row in rows] == [
        ("user.users:read", "user.users", "read", 2),
        ("user.users:write", "user.users", "write", 1),
    ]


async def test_audit_rows_are_newest_first_and_filterable(
    backend: Any, seeded: dict[str, int]
) -> None:
    directory = UserDirectory(backend)
    await directory.audit(
        actor_subject="subject-alice",
        action="role.assign",
        entity_type="user_role",
        entity_id="2:viewer",
    )
    await directory.audit(
        actor_subject="subject-bob",
        action="account.disable",
        entity_type="account",
        entity_id="subject-bob",
    )

    rows = await directory.audit_rows()

    assert all(isinstance(row, AuditRow) for row in rows)
    assert [row.action for row in rows] == ["account.disable", "role.assign"]
    assert rows[0].at.endswith("+00:00")
    assert rows[1].actor_user_id == seeded["alice"]

    filtered = await directory.audit_rows(action="role.assign")
    assert [row.action for row in filtered] == ["role.assign"]
    account_rows = await directory.audit_rows(entity_type="account")
    assert account_rows[0].entity_id == "subject-bob"


async def test_table_counts_cover_every_table_the_console_reads(
    backend: Any, seeded: dict[str, int]
) -> None:
    counts = await UserDirectory(backend).table_counts()

    assert counts == {
        "users": 2,
        "roles": 2,
        "permissions": 2,
        "groups": 0,
        "user_roles": 1,
        "audit": 0,
    }
