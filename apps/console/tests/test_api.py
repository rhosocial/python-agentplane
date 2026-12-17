# apps/console/tests/test_api.py
"""The machine surface: typed outputs, scope checks and audited writes."""

from __future__ import annotations

import sys
from pathlib import Path

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.api import ConsoleApi  # noqa: E402
from rhosocial.agentplane_console.fastapi import FastApiConsole  # noqa: E402
from rhosocial.agentplane_console.org import (  # noqa: E402
    AuditRow,
    GroupRow,
    IdentityView,
    PermissionRow,
    RoleRow,
    UserRow,
)
from rhosocial.agentplane_console.registry import AppCard  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402

from rhosocial.agentplane.security.base import Principal  # noqa: E402
from rhosocial.agentplane.security.csrf.base import CsrfConfig  # noqa: E402


class _Directory:
    def __init__(self) -> None:
        self.calls: list[tuple[str, object, object]] = []
        self.audits: list[dict[str, object]] = []
        self.changed = True

    async def users(self) -> tuple[UserRow, ...]:
        return (
            UserRow(
                id=1,
                identities=(IdentityView("keycloak", "subject-1", "Alice"),),
                roles=("admin",),
            ),
        )

    async def roles(self) -> tuple[RoleRow, ...]:
        return (RoleRow(id=1, name="admin", description="", permissions=2, members=1),)

    async def groups(self) -> tuple[GroupRow, ...]:
        return (GroupRow(id=1, name="platform", parent="", members=1, roles=1),)

    async def permissions(self) -> tuple[PermissionRow, ...]:
        return (
            PermissionRow(
                id=1,
                name="user.users:read",
                resource="user.users",
                action="read",
                effect="allow",
                roles=2,
            ),
        )

    async def audit_rows(
        self, *, limit: int = 100, action: str = "", entity_type: str = ""
    ) -> tuple[AuditRow, ...]:
        return (
            AuditRow(
                id=7,
                action="role.assign",
                entity_type="user_role",
                entity_id="1:admin",
                actor_user_id=1,
                at="2026-12-17T09:30:00+00:00",
            ),
        )

    async def assign(self, user_id: int, role: str) -> bool:
        self.calls.append(("assign", user_id, role))
        return self.changed

    async def revoke(self, user_id: int, role: str) -> bool:
        self.calls.append(("revoke", user_id, role))
        return self.changed

    async def add_member(self, group_id: int, user_id: int) -> bool:
        self.calls.append(("add", group_id, user_id))
        return self.changed

    async def remove_member(self, group_id: int, user_id: int) -> bool:
        self.calls.append(("remove", group_id, user_id))
        return self.changed

    async def audit(self, **values: object) -> None:
        self.audits.append(values)


class _Registry:
    async def cards(self) -> tuple[AppCard, ...]:
        return (
            AppCard(
                url="https://tracker.example",
                app_id="ghat",
                name="GitHub Actions Tracker",
                version="1.0.0-dev1",
                languages=("en", "zh_CN"),
                permissions=10,
                web="https://tracker.example",
                source="https://github.com/rhosocial/python-github-actions-tracker",
                license="MIT",
            ),
        )


def _api(changed: bool = True) -> tuple[ConsoleApi, _Directory]:
    directory = _Directory()
    directory.changed = changed
    return (
        ConsoleApi(directory=directory, registry=_Registry(), access=_access()),
        directory,
    )


def _access():  # noqa: ANN202
    from rhosocial.agentplane_console.access import AccessPolicy

    return AccessPolicy(admin_scope="console.admin:admin", admin_role="console-admin")


async def test_users_carry_their_identities() -> None:
    api, _directory = _api()

    users = await api.users()

    assert users[0].id == 1
    assert users[0].roles == ["admin"]
    assert users[0].identities[0].display_name == "Alice"


async def test_a_role_change_is_audited_with_the_actor() -> None:
    api, directory = _api()

    changed = await api.change_role(
        actor_subject="subject-1", user_id=2, role="viewer", revoke=False
    )

    assert changed is True
    assert directory.calls == [("assign", 2, "viewer")]
    assert directory.audits == [
        {
            "actor_subject": "subject-1",
            "action": "role.assign",
            "entity_type": "user_role",
            "entity_id": "2:viewer",
            "fallback_path": None,
        }
    ]


async def test_an_unchanged_assignment_writes_no_audit_row() -> None:
    api, directory = _api(changed=False)

    changed = await api.change_role(
        actor_subject="subject-1", user_id=2, role="viewer", revoke=True
    )

    assert changed is False
    assert directory.calls == [("revoke", 2, "viewer")]
    assert directory.audits == []


async def test_the_audit_list_is_typed() -> None:
    api, _directory = _api()

    rows = await api.audit(limit=10)

    assert rows[0].action == "role.assign"
    assert rows[0].actor_user_id == 1
    assert rows[0].at.endswith("+00:00")


def _client(scopes: str = "") -> TestClient:
    directory = _Directory()

    async def resolver(request):  # noqa: ANN001, ANN202
        value = request.headers.get("x-scopes", scopes)
        if not value:
            return None
        return Principal("machine", frozenset(value.split(",")), claims={})

    application = FastApiConsole(
        ConsoleSettings(admin_scope="console.admin:admin", admin_role="console-admin"),
        directory=directory,
        registry=_Registry(),
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()
    return TestClient(application)


def test_a_list_route_answers_without_a_scope_as_401() -> None:
    client = _client()

    assert client.get("/api/v1/users").status_code == 401


def test_a_missing_scope_is_403() -> None:
    client = _client("console.roles:read")

    assert client.get("/api/v1/users").status_code == 403


def test_a_read_scope_returns_the_typed_list() -> None:
    client = _client("console.users:read")

    response = client.get("/api/v1/users")

    assert response.status_code == 200
    assert response.json()[0]["identities"][0]["subject"] == "subject-1"


def test_a_write_scope_changes_a_role_and_reports_it() -> None:
    client = _client("console.users:write")

    response = client.put("/api/v1/users/2/roles/viewer")

    assert response.status_code == 200
    assert response.json() == {"changed": True}


def test_the_audit_route_filters_by_query() -> None:
    client = _client("console.audit:read")

    response = client.get("/api/v1/audit", params={"limit": 5, "action": "role.assign"})

    assert response.status_code == 200
    assert response.json()[0]["id"] == 7


def test_the_apps_route_reports_the_catalogue() -> None:
    client = _client("console.apps:read")

    response = client.get("/api/v1/apps")

    assert response.status_code == 200
    assert response.json()[0]["name"] == "GitHub Actions Tracker"
