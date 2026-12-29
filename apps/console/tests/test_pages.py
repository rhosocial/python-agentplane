# apps/console/tests/test_pages.py
"""The neutral page object: policy, rendering and the two organisation actions."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

import httpx  # noqa: E402
from rhosocial.agentplane_console.access import ConsolePermissions  # noqa: E402
from rhosocial.agentplane_console.i18n import ConsoleLocales, Translations  # noqa: E402
from rhosocial.agentplane_console.pages import ConsolePages  # noqa: E402
from rhosocial.agentplane_console.registry import AppCard  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402
from rhosocial.agentplane_console.widgets import WidgetService  # noqa: E402

from rhosocial.agentplane.registry import WidgetDescriptor  # noqa: E402
from rhosocial.agentplane.security.base import Principal  # noqa: E402

ADMIN = frozenset({"console.admin:admin"})


class _Directory:
    def __init__(self) -> None:
        self.calls: list[tuple[str, int, str]] = []

    async def counts(self) -> dict[str, int]:
        return {"users": 1, "roles": 1, "permissions": 2}

    async def users(self) -> tuple[SimpleNamespace, ...]:
        identity = SimpleNamespace(provider="keycloak", subject="alice", display_name="Alice")
        return (SimpleNamespace(id=1, identities=(identity,), roles=("admin",)),)

    async def roles(self) -> tuple[SimpleNamespace, ...]:
        return (SimpleNamespace(id=1, name="admin", description="", permissions=2, members=1),)

    async def assign(self, user_id: int, role: str) -> bool:
        self.calls.append(("assign", user_id, role))
        return True

    async def revoke(self, user_id: int, role: str) -> bool:
        self.calls.append(("revoke", user_id, role))
        return True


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
                license="Apache-2.0",
            ),
        )


class _WidgetRegistry:
    """A catalogue whose one application declares the widgets a test gave it."""

    def __init__(self, *widgets: WidgetDescriptor) -> None:
        self._card = AppCard(
            url="https://ghat.example", app_id="ghat", name="Tracker", widgets=widgets
        )

    async def cards(self) -> tuple[AppCard, ...]:
        return (self._card,)


def _pages(login_url: str = "") -> tuple[ConsolePages, _Directory]:
    directory = _Directory()
    settings = ConsoleSettings(
        login_url=login_url,
        admin_scope="console.admin:admin",
        apps=(),
    )
    return ConsolePages(settings, directory=directory, registry=_Registry()), directory


def _admin() -> Principal:
    return Principal("alice", ADMIN, claims={})


@pytest.mark.asyncio
async def test_an_anonymous_visitor_is_sent_to_the_user_app() -> None:
    pages, _directory = _pages(login_url="https://login.example/continue")

    page = await pages.dashboard(None, locale="en", url="https://console.example/")

    assert page.status == 303
    assert (
        page.headers["Location"] == "https://login.example/continue?next=https://console.example/"
    )


@pytest.mark.asyncio
async def test_a_visitor_without_the_admin_scope_is_refused() -> None:
    pages, _directory = _pages()

    page = await pages.users(Principal("bob", frozenset(), claims={}), locale="en", url="/users")

    assert page.status == 403
    assert "You do not have access" in page.body


@pytest.mark.asyncio
async def test_the_dashboard_shows_the_counts_and_the_cards() -> None:
    pages, _directory = _pages()

    page = await pages.dashboard(_admin(), locale="en", url="/")

    assert page.status == 200
    assert "Tracker" in page.body
    assert "ghat" in page.body
    assert ">1<" in page.body


@pytest.mark.asyncio
async def test_the_dashboard_gates_a_widget_by_the_principals_own_scopes() -> None:
    """A permission the principal does not hold leaves the summary unfetched."""
    fetched: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append(str(request.url))
        return httpx.Response(200, json={"items": []})

    widget = WidgetDescriptor(
        id="latest",
        kind="summary",
        title={"en": "Latest runs"},
        url="https://ghat.example/widgets/latest",
        required_permission="ghat.runs:read",
    )
    registry = _WidgetRegistry(widget)
    widgets = WidgetService(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    pages = ConsolePages(
        ConsoleSettings(admin_scope="console.admin:admin"),
        directory=_Directory(),
        registry=registry,
        widgets=widgets,
    )

    withheld = Principal("reader", frozenset({ConsolePermissions.APPS_READ}), claims={})
    denied = await pages.dashboard(withheld, locale="en", url="/")
    assert denied.status == 200
    assert fetched == []

    granted = Principal(
        "reader", frozenset({ConsolePermissions.APPS_READ, "ghat.runs:read"}), claims={}
    )
    shown = await pages.dashboard(granted, locale="en", url="/")
    assert shown.status == 200
    assert fetched == ["https://ghat.example/widgets/latest"]


@pytest.mark.asyncio
async def test_the_users_page_offers_one_form_per_user() -> None:
    pages, _directory = _pages()

    page = await pages.users(_admin(), locale="en", url="/users")

    assert page.status == 200
    assert 'action="/users/1/roles"' in page.body
    assert "Alice" in page.body
    assert "admin" in page.body


@pytest.mark.asyncio
async def test_a_role_change_needs_the_csrf_token() -> None:
    pages, directory = _pages()
    form = {"role": "admin", "action": "assign"}

    refused = await pages.assign_role(
        1, principal=_admin(), form=form, csrf_cookie=None, locale="en", url="/users"
    )
    assert refused.status == 403
    assert directory.calls == []

    token = pages.csrf.issue()
    accepted = await pages.assign_role(
        1,
        principal=_admin(),
        form={**form, pages.csrf.form_field: token},
        csrf_cookie=token,
        locale="en",
        url="/users",
    )
    assert accepted.status == 303
    assert directory.calls == [("assign", 1, "admin")]


@pytest.mark.asyncio
async def test_a_revocation_takes_the_same_path() -> None:
    pages, directory = _pages()
    token = pages.csrf.issue()

    await pages.assign_role(
        1,
        principal=_admin(),
        form={pages.csrf.form_field: token, "role": "admin", "action": "revoke"},
        csrf_cookie=token,
        locale="en",
        url="/users",
    )

    assert directory.calls == [("revoke", 1, "admin")]


def test_the_six_languages_and_the_chinese_normalisation() -> None:
    policy = ConsoleLocales.policy(ConsoleSettings())

    assert policy.catalog("zh-TW") == "zh_CN"
    assert policy.catalog("pt-BR") == "es"
    assert policy.catalog("uk-UA") == "ru"
    assert policy.catalog("de-DE") == "en"
    assert policy.resolve(accept_language="de-DE, fr;q=0.8") == "fr"


def test_each_catalogue_loads_and_translates_one_sentence() -> None:
    expected = {
        "zh_CN": "管理控制台",
        "ar": "وحدة التحكم الإدارية",
        "fr": "Console de gestion",
        "ru": "Консоль управления",
        "es": "Consola de administración",
    }
    for locale, sentence in expected.items():
        assert Translations.load(locale).gettext("Management console") == sentence
