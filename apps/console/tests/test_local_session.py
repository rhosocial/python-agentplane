# apps/console/tests/test_local_session.py

"""The console's local-identity session adapter, against a real SQLite schema.

The console reads the same identity database as the bundled user app, so the
adapter is exercised against the library's own schema rather than a fake.
"""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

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
from rhosocial.agentplane_console.access import ConsolePermissions  # noqa: E402
from rhosocial.agentplane_console.session import LocalSessionIdentity  # noqa: E402
from rhosocial.user.app.local.auth import (  # noqa: E402
    AsyncUserAccessToken,
    AsyncUserSession,
    create_access_token_async,
    create_session_async,
    revoke_session_async,
)
from rhosocial.user.app.local.profile import (  # noqa: E402
    AsyncUserInfo,
    create_user_async,
    user_info_async,
)
from rhosocial.user.identity.models import AsyncUser  # noqa: E402
from rhosocial.user.rbac.models import (  # noqa: E402
    AsyncPermission,
    AsyncRole,
    AsyncRolePermission,
    AsyncUserRole,
)
from rhosocial.user.schema import create_all_async, drop_all_async  # noqa: E402

MODELS = (AsyncUser, AsyncUserInfo, AsyncUserSession, AsyncUserAccessToken)


def _all_models():
    from rhosocial.user.app.local.bootstrap import ASYNC_MODELS

    return ASYNC_MODELS


class _Request:
    def __init__(self, cookies=None, headers=None) -> None:
        self.cookies = cookies or {}
        self.headers = headers or {}


@pytest_asyncio.fixture
async def backend(tmp_path: Path) -> AsyncIterator[Any]:
    """A SQLite database carrying the identity schema, models bound to it."""
    config = SQLiteConnectionConfig(database=str(tmp_path / "console.db"))
    await AsyncUser.configure(config, AsyncSQLiteBackend)
    storage = AsyncUser.backend()
    for model in _all_models():
        model.__backend__ = storage
    await create_all_async(storage)
    try:
        yield storage
    finally:
        await drop_all_async(storage)
        for model in _all_models():
            model.__backend__ = None
        await storage.disconnect()


async def _grant_identity_read(user) -> None:
    role = AsyncRole(name="identity_admin", description="test")
    await role.save()
    permission = AsyncPermission(
        name="user.users:read", resource="user.users", action="read"
    )
    await permission.save()
    await AsyncRolePermission(role_id=role.id, permission_id=permission.id).save()
    await AsyncUserRole(user_id=user.id, role_id=role.id).save()


async def test_the_session_cookie_resolves_to_the_local_user(backend):
    user = await create_user_async("alice", "alice@example.io")
    issued = await create_session_async(user)

    principal = await LocalSessionIdentity(backend)(
        _Request(cookies={"RHOSOCIAL_SESSION": issued.raw_token})
    )

    assert principal is not None
    assert principal.subject == str(user.id)
    assert principal.scopes == frozenset()


async def test_an_identity_reader_gets_the_console_permissions(backend):
    user = await create_user_async("admin", "admin@example.io")
    await _grant_identity_read(user)
    issued = await create_session_async(user)

    principal = await LocalSessionIdentity(backend)(
        _Request(cookies={"RHOSOCIAL_SESSION": issued.raw_token})
    )

    assert principal is not None
    assert ConsolePermissions.USERS_READ in principal.scopes
    assert ConsolePermissions.ADMIN in principal.scopes


async def test_a_revoked_session_is_anonymous(backend):
    user = await create_user_async("alice", "alice@example.io")
    issued = await create_session_async(user)
    await revoke_session_async(issued.raw_token)

    assert await LocalSessionIdentity(backend)(
        _Request(cookies={"RHOSOCIAL_SESSION": issued.raw_token})
    ) is None


async def test_a_disabled_account_is_anonymous(backend):
    user = await create_user_async("alice", "alice@example.io")
    issued = await create_session_async(user)
    info = await user_info_async(user)
    info.status = "disabled"
    await info.save()

    assert await LocalSessionIdentity(backend)(
        _Request(cookies={"RHOSOCIAL_SESSION": issued.raw_token})
    ) is None


async def test_a_bearer_access_token_is_accepted_too(backend):
    user = await create_user_async("alice", "alice@example.io")
    issued = await create_access_token_async(user, "machine")

    principal = await LocalSessionIdentity(backend)(
        _Request(headers={"authorization": f"Bearer {issued.raw_token}"})
    )

    assert principal is not None
    assert principal.subject == str(user.id)


async def test_no_cookie_is_anonymous(backend):
    assert await LocalSessionIdentity(backend)(_Request()) is None
