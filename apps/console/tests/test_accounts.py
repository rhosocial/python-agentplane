# apps/console/tests/test_accounts.py
"""Keycloak account administration: the page, the two writes and the CSRF gate."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.fastapi import FastApiConsole  # noqa: E402
from rhosocial.agentplane_console.pages import ConsolePages  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402

from rhosocial.agentplane.security.base import Principal  # noqa: E402
from rhosocial.agentplane.security.csrf.base import CsrfConfig  # noqa: E402

ADMIN = frozenset({"console.admin:admin"})


class _Identity:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, object]] = []

    async def users(self, search: str = "") -> tuple[SimpleNamespace, ...]:
        return (
            SimpleNamespace(
                id="u1",
                username="alice",
                email="alice@example.com",
                enabled=True,
                roles=("console-admin",),
            ),
        )

    async def roles(self) -> tuple[SimpleNamespace, ...]:
        return (SimpleNamespace(id="r1", name="console-admin", description=""),)

    async def set_enabled(self, user_id: str, enabled: bool) -> None:
        self.calls.append(("enabled", user_id, enabled))

    async def grant_role(self, user_id: str, role: str) -> bool:
        self.calls.append(("grant", user_id, role))
        return True

    async def revoke_role(self, user_id: str, role: str) -> bool:
        self.calls.append(("revoke", user_id, role))
        return True


class _Directory:
    def __init__(self) -> None:
        self.audits: list[dict[str, object]] = []

    async def counts(self) -> dict[str, int]:
        return {}

    async def users(self):  # noqa: ANN201
        return ()

    async def roles(self):  # noqa: ANN201
        return ()

    async def assign(self, user_id: int, role: str) -> bool:
        return True

    async def revoke(self, user_id: int, role: str) -> bool:
        return True

    async def audit(self, **values: object) -> None:
        self.audits.append(values)


def _admin() -> Principal:
    return Principal("alice", ADMIN, claims={})


def _pages(identity: _Identity | None) -> tuple[ConsolePages, _Identity, _Directory]:
    directory = _Directory()
    admin = identity or _Identity()
    settings = ConsoleSettings(admin_scope="console.admin:admin")
    return (
        ConsolePages(settings, directory=directory, identity=admin),
        admin,
        directory,
    )


async def test_the_accounts_page_lists_the_realm_accounts() -> None:
    pages, _identity, _directory = _pages(_Identity())

    page = await pages.accounts(_admin(), locale="en", url="/accounts")

    assert page.status == 200
    assert "alice" in page.body
    assert "console-admin" in page.body


async def test_without_administration_the_page_says_so() -> None:
    pages, _identity, _directory = _pages(None)
    pages.identity = None

    page = await pages.accounts(_admin(), locale="en", url="/accounts")

    assert page.status == 200
    assert "not configured" in page.body


async def test_disabling_an_account_needs_csrf_and_records_it() -> None:
    pages, identity, directory = _pages(_Identity())
    form = {"enabled": "no"}

    refused = await pages.set_account_enabled(
        "u1", principal=_admin(), form=form, csrf_cookie=None, locale="en", url="/accounts"
    )
    assert refused.status == 403
    assert identity.calls == []

    token = pages.csrf.issue()
    accepted = await pages.set_account_enabled(
        "u1",
        principal=_admin(),
        form={**form, pages.csrf.form_field: token},
        csrf_cookie=token,
        locale="en",
        url="/accounts",
    )
    assert accepted.status == 303
    assert identity.calls == [("enabled", "u1", False)]
    assert directory.audits[-1]["action"] == "account.disable"


async def test_a_realm_role_change_takes_the_same_path() -> None:
    pages, identity, directory = _pages(_Identity())
    token = pages.csrf.issue()

    await pages.set_account_role(
        "u1",
        principal=_admin(),
        form={pages.csrf.form_field: token, "role": "console-admin", "action": "grant"},
        csrf_cookie=token,
        locale="en",
        url="/accounts",
    )

    assert identity.calls == [("grant", "u1", "console-admin")]
    assert directory.audits[-1]["action"] == "account.role.grant"


def _client() -> TestClient:
    directory = _Directory()

    async def resolver(request):  # noqa: ANN001, ANN202
        if request.headers.get("x-admin") == "yes":
            return Principal("alice", ADMIN, claims={})
        return None

    application = FastApiConsole(
        ConsoleSettings(admin_scope="console.admin:admin"),
        directory=directory,
        identity=_Identity(),
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()
    return TestClient(application)


def test_the_accounts_route_renders_for_an_administrator() -> None:
    client = _client()

    response = client.get("/accounts", headers={"x-admin": "yes"})

    assert response.status_code == 200
    assert "alice@example.com" in response.text


def test_the_enable_route_is_csrf_protected() -> None:
    client = _client()

    refused = client.post(
        "/accounts/u1/enabled", data={"enabled": "no"}, headers={"x-admin": "yes"}
    )
    assert refused.status_code == 403

    client.get("/accounts", headers={"x-admin": "yes"})
    token = client.cookies.get("csrf_token")
    accepted = client.post(
        "/accounts/u1/enabled",
        data={"enabled": "no", "csrf_token": token},
        headers={"x-admin": "yes"},
        follow_redirects=False,
    )
    assert accepted.status_code == 303
