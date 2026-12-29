# apps/console/tests/test_fastapi.py
"""The adapter: session gate, CSP, locale switch and the CSRF-protected form."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.fastapi import STATIC_DIR, FastApiConsole  # noqa: E402
from rhosocial.agentplane_console.registry import AppCard  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402

from rhosocial.agentplane.security.base import Principal  # noqa: E402
from rhosocial.agentplane.security.csrf.base import CsrfConfig  # noqa: E402


class _Directory:
    def __init__(self) -> None:
        self.calls: list[tuple[object, ...]] = []
        self.audits: list[dict[str, object]] = []

    async def counts(self) -> dict[str, int]:
        return {"users": 1, "roles": 1, "permissions": 2}

    async def users(self):  # noqa: ANN201 - the page only reads attributes
        identity = SimpleNamespace(provider="keycloak", subject="alice", display_name="Alice")
        return (SimpleNamespace(id=1, identities=(identity,), roles=("admin",)),)

    async def roles(self):  # noqa: ANN201
        return (SimpleNamespace(id=1, name="admin", description="", permissions=2, members=1),)

    async def assign(self, user_id: int, role: str) -> bool:
        self.calls.append(("assign", user_id, role))
        return True

    async def revoke(self, user_id: int, role: str) -> bool:
        self.calls.append(("revoke", user_id, role))
        return True

    async def add_member(self, group_id: int, user_id: int) -> bool:
        self.calls.append(("add_member", group_id, user_id))
        return True

    async def remove_member(self, group_id: int, user_id: int) -> bool:
        self.calls.append(("remove_member", group_id, user_id))
        return True

    async def audit(self, **values: object) -> None:
        self.audits.append(values)


class _Registry:
    async def cards(self) -> tuple[AppCard, ...]:
        return (
            AppCard(
                url="https://tracker.example",
                app_id="ghat",
                name="Tracker",
                version="1.0.0",
                languages=("en",),
                permissions=3,
                widgets=(),
            ),
        )


def _client(login_url: str = "", **settings_kwargs: object) -> tuple[TestClient, _Directory]:
    directory = _Directory()

    async def resolver(request):  # noqa: ANN001, ANN202 - the injected seam
        if request.headers.get("x-admin") == "yes":
            return Principal("alice", frozenset({"console.admin:admin"}), claims={})
        return None

    settings = ConsoleSettings(
        login_url=login_url, admin_scope="console.admin:admin", **settings_kwargs
    )
    application = FastApiConsole(
        settings,
        directory=directory,
        registry=_Registry(),
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()
    return TestClient(application), directory


def test_an_anonymous_visitor_is_redirected_to_sign_in() -> None:
    client, _directory = _client(login_url="https://login.example/continue")

    response = client.get("/", follow_redirects=False)

    assert response.status_code == 303
    assert response.headers["location"].startswith("https://login.example/continue?next=")


def test_an_administrator_sees_the_dashboard_and_the_policy() -> None:
    client, _directory = _client()

    response = client.get("/", headers={"x-admin": "yes"})

    assert response.status_code == 200
    assert "Tracker" in response.text
    assert "Content-Security-Policy" in response.headers
    assert "script-src 'self'" in response.headers["Content-Security-Policy"]


def test_a_role_change_needs_the_csrf_cookie() -> None:
    client, directory = _client()

    refused = client.post("/users/1/roles", data={"role": "admin"}, headers={"x-admin": "yes"})
    assert refused.status_code == 403
    assert directory.calls == []

    client.get("/users", headers={"x-admin": "yes"})
    token = client.cookies.get("csrf_token")
    accepted = client.post(
        "/users/1/roles",
        data={"role": "admin", "action": "assign", "csrf_token": token},
        headers={"x-admin": "yes"},
        follow_redirects=False,
    )
    assert accepted.status_code == 303
    assert directory.calls == [("assign", 1, "admin")]


def test_a_rest_role_change_audits_the_signed_in_subject() -> None:
    """The route reads the principal's typed subject, not a duck-typed one."""
    client, directory = _client()

    response = client.put("/api/v1/users/2/roles/viewer", headers={"x-admin": "yes"})

    assert response.status_code == 200
    assert directory.calls == [("assign", 2, "viewer")]
    assert directory.audits[-1]["actor_subject"] == "alice"
    assert directory.audits[-1]["action"] == "role.assign"


def test_a_rest_membership_change_audits_the_signed_in_subject() -> None:
    client, directory = _client()

    response = client.put("/api/v1/groups/3/members/2", headers={"x-admin": "yes"})

    assert response.status_code == 200
    assert directory.calls == [("add_member", 3, 2)]
    assert directory.audits[-1]["actor_subject"] == "alice"
    assert directory.audits[-1]["action"] == "group.member.add"


def test_the_language_switch_sets_the_cookie_and_survives() -> None:
    client, _directory = _client()

    switched = client.get("/locale/zh-CN?next=/", follow_redirects=False)

    assert switched.status_code == 303
    assert client.cookies.get("RHOSOCIAL_LOCALE") == "zh-CN"
    page = client.get("/", headers={"x-admin": "yes"})
    # The dashboard heading is translated; the document language follows too.
    assert "概览" in page.text
    assert 'lang="zh-CN"' in page.text


def test_probes_need_no_session() -> None:
    client, _directory = _client()

    assert client.get("/livez").status_code == 200
    assert client.get("/healthz").status_code == 200


def test_a_fixed_language_hides_the_switcher_and_the_route() -> None:
    client, _directory = _client(locale_mode="fixed", locale="zh-CN")

    page = client.get("/", headers={"x-admin": "yes"})

    assert page.status_code == 200
    assert "概览" in page.text
    assert 'lang="zh-CN"' in page.text
    assert "data-locale-switch" not in page.text
    assert client.get("/locale/fr", follow_redirects=False).status_code == 404


def test_a_fixed_language_ignores_a_stored_choice() -> None:
    client, _directory = _client(locale_mode="fixed", locale="zh-CN")
    client.cookies.set("RHOSOCIAL_LOCALE", "fr")

    page = client.get("/", headers={"x-admin": "yes"})

    assert "概览" in page.text


def test_auto_mode_follows_the_browser_header() -> None:
    client, _directory = _client()

    page = client.get("/", headers={"x-admin": "yes", "accept-language": "fr-FR, en;q=0.5"})

    assert "Tableau de bord" in page.text
    assert 'lang="fr"' in page.text


def test_the_shared_stylesheets_load_before_the_console_sheet() -> None:
    client, _directory = _client()

    page = client.get("/", headers={"x-admin": "yes"})

    tokens = page.text.index("/static/webui/tokens.css")
    base = page.text.index("/static/webui/base.css")
    console = page.text.index("/static/console.css")
    assert tokens < base < console


def test_the_shared_stylesheets_are_served() -> None:
    client, _directory = _client()

    tokens = client.get("/static/webui/tokens.css")
    base = client.get("/static/webui/base.css")
    console = client.get("/static/console.css")

    assert tokens.status_code == 200
    assert "--accent" in tokens.text
    assert base.status_code == 200
    assert ".sr-only" in base.text
    assert console.status_code == 200


def test_a_rendered_page_keeps_the_console_components() -> None:
    client, _directory = _client()

    page = client.get("/", headers={"x-admin": "yes"})

    for component in ('class="topbar"', 'class="stats"', 'class="stat"', 'class="card"'):
        assert component in page.text


def test_the_console_sheet_no_longer_copies_the_shared_tokens() -> None:
    text = (STATIC_DIR / "console.css").read_text(encoding="utf-8")

    assert ":root" not in text
    assert "prefers-color-scheme" not in text
    assert "body {" not in text
    assert "var(--accent)" in text
