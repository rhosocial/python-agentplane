# apps/console/tests/test_deployment_defaults.py
"""Deployment values a console must be able to rename, defaults unchanged.

The console shares the browser with the identity application, so the cookie
names it reads are the deployment's, not the console's: an installation that
renamed the user app's CSRF or access cookie must be able to say so here, and
an installation that did not must keep exactly the names it had before.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.pages import ConsolePages  # noqa: E402
from rhosocial.agentplane_console.session import SessionIdentity  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402


class _Request:
    """The two request parts the session adapter reads."""

    def __init__(self, cookies: dict[str, str]) -> None:
        self.cookies = cookies
        self.headers: dict[str, str] = {}


def test_the_csrf_cookie_defaults_to_the_user_apps_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CONSOLE_CSRF_COOKIE", raising=False)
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
