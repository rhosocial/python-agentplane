# apps/console/tests/test_deployment_defaults.py
"""Deployment values a console must be able to rename, defaults unchanged.

The console shares the browser with the identity application, so the cookie
names it reads are the deployment's, not the console's: an installation that
renamed the user app's CSRF or access cookie must be able to say so here, and
an installation that did not must keep exactly the names it had before.

Names are owned by the platform (rule 5 of the deployment configuration
policy): `APP_BRAND` (default `RHOSOCIAL`) is read once, and every variable is
composed `<BRAND>_CONSOLE_<FIELD>`. A deployment running under `ACME` reads
`ACME_CONSOLE_ACCESS_COOKIE`; the pre-brand `CONSOLE_*` names stay readable for
one release as aliases.
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.pages import ConsolePages  # noqa: E402
from rhosocial.agentplane_console.session import SessionIdentity  # noqa: E402
from rhosocial.agentplane_console.settings import (  # noqa: E402
    ConsoleSettings,
    Environment,
)


class _Request:
    """The two request parts the session adapter reads."""

    def __init__(self, cookies: dict[str, str]) -> None:
        self.cookies = cookies
        self.headers: dict[str, str] = {}


@pytest.fixture
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> pytest.MonkeyPatch:
    """No brand and no console variable, so a test starts from the defaults."""
    for name in list(os.environ):
        branded = name == Environment.BRAND_VARIABLE or "_CONSOLE_" in name
        if branded or name.startswith(f"{Environment.APP_SEGMENT}_"):
            monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_the_csrf_cookie_defaults_to_the_user_apps_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CONSOLE_CSRF_COOKIE", raising=False)
    monkeypatch.delenv("RHOSOCIAL_CONSOLE_CSRF_COOKIE", raising=False)
    default = ConsoleSettings.from_env()

    monkeypatch.setenv("CONSOLE_CSRF_COOKIE", "tenant_csrf")
    overridden = ConsoleSettings.from_env()

    assert default.csrf_cookie == "csrf_token"
    assert overridden.csrf_cookie == "tenant_csrf"


def test_the_pages_configure_the_csrf_cookie_from_settings() -> None:
    assert ConsolePages(ConsoleSettings()).csrf.cookie_name == "csrf_token"
    assert (
        ConsolePages(ConsoleSettings(csrf_cookie="tenant_csrf")).csrf.cookie_name == "tenant_csrf"
    )


def test_the_session_adapter_reads_the_configured_access_cookie() -> None:
    adapter = SessionIdentity(None, cookie_name="tenant_access")  # type: ignore[arg-type]

    assert adapter.credential(_Request({"tenant_access": "token"})) == "token"
    assert adapter.credential(_Request({"RHOSOCIAL_ACCESS": "token"})) is None


class TestBrandedNames:
    """Rule 5: `<BRAND>_CONSOLE_<FIELD>`, with the old name as one alias."""

    def test_the_defaults_do_not_change_without_a_brand(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        settings = ConsoleSettings.from_env()

        assert settings.issuer == ""
        assert settings.access_cookie == "RHOSOCIAL_ACCESS"
        assert settings.csrf_cookie == "csrf_token"
        assert settings.admin_scope == "console.admin:admin"
        assert settings.admin_role == "console-admin"
        assert settings.host == "127.0.0.1"
        assert settings.port == 8090

    def test_naming_the_default_brand_is_the_same_deployment(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        named = ConsoleSettings.from_env({"APP_BRAND": "RHOSOCIAL"})
        unnamed = ConsoleSettings.from_env({})

        assert named == unnamed
        assert unnamed.access_cookie == "RHOSOCIAL_ACCESS"

    def test_a_brand_renames_every_console_name(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        monkeypatch = clean_environment
        monkeypatch.setenv("APP_BRAND", "ACME")
        monkeypatch.setenv("ACME_CONSOLE_ACCESS_COOKIE", "acme_access")
        monkeypatch.setenv("ACME_CONSOLE_CSRF_COOKIE", "acme_csrf")
        monkeypatch.setenv("ACME_CONSOLE_ISSUER", "https://acme.example/realms/acme")
        monkeypatch.setenv("ACME_CONSOLE_PORT", "9000")
        # The default brand's spelling is not read once the deployment names its own.
        monkeypatch.setenv("RHOSOCIAL_CONSOLE_ACCESS_COOKIE", "not_read")

        settings = ConsoleSettings.from_env()

        assert settings.access_cookie == "acme_access"
        assert settings.csrf_cookie == "acme_csrf"
        assert settings.issuer == "https://acme.example/realms/acme"
        assert settings.port == 9000

    def test_the_brand_composes_the_whole_identity_block(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        monkeypatch = clean_environment
        monkeypatch.setenv("APP_BRAND", "ACME")
        monkeypatch.setenv("ACME_CONSOLE_ADMIN_ROLE", "acme-admin")
        monkeypatch.setenv("ACME_CONSOLE_ADMIN_SCOPE", "acme.console:admin")
        monkeypatch.setenv("ACME_CONSOLE_KC_ADMIN_CLIENT_ID", "console-admin")
        monkeypatch.setenv("ACME_CONSOLE_KC_REALM", "acme")
        monkeypatch.setenv("ACME_CONSOLE_LOCALE", "fr")
        monkeypatch.setenv("ACME_CONSOLE_HOST", "0.0.0.0")

        settings = ConsoleSettings.from_env()

        assert settings.admin_role == "acme-admin"
        assert settings.admin_scope == "acme.console:admin"
        assert settings.kc_admin_client_id == "console-admin"
        assert settings.kc_realm == "acme"
        assert settings.locale == "fr"
        assert settings.host == "0.0.0.0"

    def test_the_identity_database_reads_the_user_apps_names_under_the_brand(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        monkeypatch = clean_environment
        monkeypatch.setenv("APP_BRAND", "ACME")
        monkeypatch.setenv("ACME_USER_DB_HOST", "db.acme.example")

        settings = ConsoleSettings.from_env()

        assert settings.db_host == "db.acme.example"

    def test_the_pre_brand_name_still_works_alone(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        monkeypatch = clean_environment
        monkeypatch.setenv("CONSOLE_COOKIE", "legacy_access")
        monkeypatch.setenv("CONSOLE_CSRF_COOKIE", "legacy_csrf")
        monkeypatch.setenv("CONSOLE_ISSUER", "https://legacy.example/realms/legacy")

        settings = ConsoleSettings.from_env()

        assert settings.access_cookie == "legacy_access"
        assert settings.csrf_cookie == "legacy_csrf"
        assert settings.issuer == "https://legacy.example/realms/legacy"

    def test_the_branded_name_wins_over_the_alias(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        monkeypatch = clean_environment
        monkeypatch.setenv("RHOSOCIAL_CONSOLE_ACCESS_COOKIE", "branded_access")
        monkeypatch.setenv("CONSOLE_COOKIE", "legacy_access")

        assert ConsoleSettings.from_env().access_cookie == "branded_access"

    def test_reading_the_alias_is_reported_once(
        self,
        clean_environment: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        clean_environment.setenv("CONSOLE_COOKIE", "legacy_access")

        with caplog.at_level(logging.WARNING, logger="rhosocial.agentplane_console.settings"):
            settings = ConsoleSettings.from_env()

        assert settings.access_cookie == "legacy_access"
        assert "CONSOLE_COOKIE" in caplog.text
        assert "RHOSOCIAL_CONSOLE_ACCESS_COOKIE" in caplog.text

    def test_a_renamed_field_reads_both_of_its_old_spellings(
        self, clean_environment: pytest.MonkeyPatch
    ) -> None:
        # The deploy tool spelled the renamed field in branded form; both the
        # pre-brand name and that spelling are aliases for one release.
        names = Environment({}, brand="ACME")

        assert names.name("KC_BASE_URL") == "ACME_CONSOLE_KC_BASE_URL"
        assert names.aliases("KC_BASE_URL") == (
            "CONSOLE_KEYCLOAK_URL",
            "ACME_CONSOLE_KEYCLOAK_URL",
        )
        assert names.aliases("ISSUER") == ("CONSOLE_ISSUER",)
