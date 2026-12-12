# src/rhosocial/agentplane/security/csrf/base.py

"""CSRF value objects and pure helpers (double-submit cookie).

CSRF answers "this write request came from our own frontend", not "who is the
user": the token is random, is never bound to a user, and is only checked for
write methods. Standard library only.
"""

from __future__ import annotations

import secrets
from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class CsrfConfig:
    """Where the token travels and how the cookie is set."""

    cookie_name: str = "csrf_token"
    header_name: str = "X-CSRF-Token"
    form_field: str = "csrf_token"
    same_site: str = "lax"
    secure: bool = False
    methods: frozenset[str] = frozenset({"POST", "PUT", "PATCH", "DELETE"})

    def issue(self) -> str:
        """A fresh random token (the adapter sets it as a cookie)."""
        return secrets.token_urlsafe(32)

    def requires_check(self, method: str) -> bool:
        return method.upper() in self.methods


def verify(cookie: str | None, presented: str | None) -> bool:
    """Constant-time comparison of the cookie and the echoed token."""
    if not cookie or not presented:
        return False
    return secrets.compare_digest(cookie, presented)


def presented_token(
    config: CsrfConfig,
    *,
    header: str | None = None,
    form: Mapping[str, str] | None = None,
) -> str | None:
    """The token the client echoed: header first, then the form field."""
    if header:
        return header
    if form:
        return form.get(config.form_field)
    return None


def check(
    config: CsrfConfig,
    *,
    method: str,
    cookie: str | None,
    header: str | None = None,
    form: Mapping[str, str] | None = None,
) -> bool:
    """Full decision: reads always pass, writes must echo the cookie."""
    if not config.requires_check(method):
        return True
    return verify(cookie, presented_token(config, header=header, form=form))


def cookie_header(config: CsrfConfig, token: str) -> str:
    """Build the ``Set-Cookie`` value (deliberately not HttpOnly)."""
    parts = [
        f"{config.cookie_name}={token}",
        "Path=/",
        f"SameSite={config.same_site.title()}",
    ]
    if config.secure:
        parts.append("Secure")
    return "; ".join(parts)
