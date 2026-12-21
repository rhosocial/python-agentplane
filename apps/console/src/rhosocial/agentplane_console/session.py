# apps/console/src/rhosocial/agentplane_console/session.py

"""Read the browser's session cookie and turn it into a principal.

Signing in is not the console's job. Two identity systems are supported, chosen
once at deployment:

* ``local`` -- the bundled user application writes an opaque session token into
  ``RHOSOCIAL_SESSION``. The token is checked against the shared identity
  database with the same helper the user app itself uses, so a revoked session
  or a disabled account is refused on the next request.
* ``agentplane`` -- the user app runs the OIDC flow and writes a short-lived
  access token into ``RHOSOCIAL_ACCESS``; the framework resolver verifies it
  locally against a cached JWKS.

Neither path calls the issuer on the request path, and a missing or invalid
cookie is an anonymous visitor, not an error.
"""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import asynccontextmanager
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


def _identity_models() -> tuple:
    """Every identity model the console may read while resolving a caller.

    The full application set, because the RBAC check walks roles, permissions,
    groups and relation tuples as well as the account itself.
    """
    from rhosocial.user.app.local.bootstrap import ASYNC_MODELS

    return ASYNC_MODELS


@asynccontextmanager
async def _identity_scope(backend):
    """Bind the identity models to the console's identity connection.

    Model binding is class-level state, so it is restored rather than cleared:
    the console's other services bind their own sets the same way.
    """
    models = _identity_models()
    previous = [(model, model.__backend__) for model in models]
    for model in models:
        model.__backend__ = backend
    try:
        yield
    finally:
        for model, prior in previous:
            model.__backend__ = prior


class LocalSessionIdentity:
    """An async ``request -> Principal`` over the local user app's cookie.

    The cookie is opaque: the identity application's ``user_sessions`` row is
    the only thing that can turn it into a user, and this adapter calls the same
    check its own web pages do. An ``Authorization: Bearer`` header is accepted
    too, as a personal access token, so machine clients use the same path.
    """

    def __init__(
        self, backend, *, cookie_name: str = "RHOSOCIAL_SESSION"
    ) -> None:
        self._backend = backend
        self._cookie_name = cookie_name

    def credential(self, request: BrowserRequest) -> str | None:
        header = str(request.headers.get("authorization", "") or "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        return request.cookies.get(self._cookie_name)

    async def __call__(self, request: BrowserRequest) -> Principal | None:
        if self._backend is None:
            return None
        header = str(request.headers.get("authorization", "") or "")
        scheme, _, value = header.partition(" ")
        bearer = value.strip() if scheme.lower() == "bearer" else ""
        cookie = request.cookies.get(self._cookie_name)
        if not bearer and not cookie:
            return None

        async with _identity_scope(self._backend):
            if bearer:
                from rhosocial.user.app.local.auth import (
                    authenticate_access_token_async,
                )

                authenticated = await authenticate_access_token_async(bearer)
                user = authenticated.user if authenticated is not None else None
            else:
                from rhosocial.user.app.local.auth import authenticate_session_async

                session = await authenticate_session_async(cookie)
                user = session.user if session is not None else None
            if user is None:
                return None
            scopes = await self._permissions(user)

        return Principal(subject=str(user.id), scopes=scopes, client_id="self")

    @staticmethod
    async def _permissions(user) -> frozenset[str]:
        """Console permissions for a local account.

        The console is an administration surface. A local account that may read
        the identity domain gets the whole console permission set; everyone else
        gets nothing. Fine-grained delegation stays in the identity app's RBAC,
        which is the one place that decides ``user.*`` permissions.
        """
        from rhosocial.user.rbac.checker import AsyncPermissionChecker

        from .access import ConsolePermissions

        checker = AsyncPermissionChecker(ttl_seconds=0)
        if await checker.can(user, "read", "user.users"):
            return ConsolePermissions.ALL
        return frozenset()
