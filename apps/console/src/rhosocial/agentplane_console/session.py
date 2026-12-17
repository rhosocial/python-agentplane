# apps/console/src/rhosocial/agentplane_console/session.py

"""Read the browser's session cookie and turn it into a principal.

Signing in is not the console's job: the user app runs the OIDC flow and writes
a short-lived access token into an HttpOnly cookie. This adapter only reads that
credential and hands it to the framework's resolver, which verifies it locally
against a cached JWKS. The request path never calls the issuer, and a missing or
invalid cookie is an anonymous visitor, not an error.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from rhosocial.agentplane.security.async_ import AsyncPrincipalResolver
from rhosocial.agentplane.security.base import Principal


class BrowserRequest(Protocol):
    """The parts of a request this adapter reads."""

    @property
    def headers(self) -> Mapping[str, str]: ...

    @property
    def cookies(self) -> Mapping[str, str]: ...


class SessionIdentity:
    """An async ``request -> Principal | None`` over the user app's cookie."""

    def __init__(
        self,
        resolver: AsyncPrincipalResolver,
        *,
        cookie_name: str = "RHOSOCIAL_ACCESS",
    ) -> None:
        self._resolver = resolver
        self._cookie_name = cookie_name

    async def __call__(self, request: BrowserRequest) -> Principal | None:
        return await self._resolver.resolve(self.credential(request))

    def credential(self, request: BrowserRequest) -> str | None:
        """The token the request carries; an explicit bearer wins over the cookie."""
        header = str(request.headers.get("authorization", "") or "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        return request.cookies.get(self._cookie_name)
