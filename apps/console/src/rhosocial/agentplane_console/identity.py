# apps/console/src/rhosocial/agentplane_console/identity.py

"""The console's hand on the Keycloak realm: accounts and their realm roles.

The identity database is where the console reads the organisation (see
``org.py``); the realm is where Keycloak itself says which accounts exist and
what they may do, and only Keycloak's own Admin API may change that. This module
is the one place that talks to that API:

- one service account signs in with ``client_credentials``, and its token is
  kept until shortly before it expires, so a page costs no extra round trip;
- every admin call carries that token, and a single 401 is answered by fetching
  a fresh one and trying again — once, so a broken account cannot loop;
- a failing call raises :class:`IdentityAdminError` with the status, because a
  page that silently shows "no users" is worse than one that shows an error.

Only the async form exists: the console is an async application, so there is no
synchronous twin to keep in step. The client is injected in tests (an
``httpx.MockTransport``); production creates one per request, so a hanging
Keycloak cannot hold a connection open forever.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

#: How long before the announced expiry a token is treated as spent.
_TOKEN_SKEW_SECONDS = 30.0


@dataclass(frozen=True)
class RealmUser:
    """One account in the realm, with the realm roles it carries."""

    id: str
    username: str
    email: str
    enabled: bool
    roles: tuple[str, ...] = ()


@dataclass(frozen=True)
class RealmRole:
    """One realm role: what it is called and what it is for."""

    id: str
    name: str
    description: str = ""


class IdentityAdminError(RuntimeError):
    """A Keycloak admin call that did not answer usefully.

    *status* is the HTTP status Keycloak answered with, or ``0`` when there was
    no answer at all (a connection that failed, a timeout). *message* is the
    short explanation Keycloak gave, or the transport's own words.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(f"keycloak admin request failed ({status}): {message}")
        self.status = status
        self.message = message


class KeycloakAdmin:
    """Accounts and realm roles, through the realm's Admin API.

    The service account is configured once at assembly time; the token it
    obtains is cached on the instance and shared by every call, because one
    console serves many pages and the token is the same for all of them.
    """

    #: Where a service account exchanges its credentials for a token.
    TOKEN_PATH = "/realms/{realm}/protocol/openid-connect/token"
    #: Where the realm's own administration lives.
    ADMIN_PATH = "/admin/realms/{realm}"
    #: The realm-level role mappings of one account.
    MAPPINGS_PATH = "/users/{user}/role-mappings/realm"

    def __init__(
        self,
        *,
        base_url: str,
        realm: str,
        client_id: str,
        client_secret: str,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._realm = realm
        self._client_id = client_id
        self._client_secret = client_secret
        self._client = client
        self._timeout = timeout_seconds
        self._token = ""
        self._expires_at = 0.0
        self._lock = asyncio.Lock()

    @property
    def realm(self) -> str:
        """The realm this client administers."""
        return self._realm

    # --- reading -----------------------------------------------------------

    async def users(
        self, search: str = "", *, first: int = 0, limit: int = 50
    ) -> tuple[RealmUser, ...]:
        """Accounts whose name, e-mail or attributes match *search*.

        Keycloak's ``search`` is one string over several fields, so the caller
        passes what the operator typed and gets the realm's own idea of a match.
        Realm roles are filled in per account — the realm has no bulk endpoint
        for them — and those lookups go together, because the page waits for all
        of them before it draws anything.
        """
        params: dict[str, str | int] = {"first": first, "max": limit}
        if search:
            params["search"] = search
        records = await self._call("GET", self._path("/users"), params=params)
        if not isinstance(records, list):
            return ()
        wanted = [record for record in records if self._mapping(record)]
        return tuple(await asyncio.gather(*[self._user(record) for record in wanted]))

    async def roles(self) -> tuple[RealmRole, ...]:
        """Every realm role, as the realm declares them."""
        records = await self._call("GET", self._path("/roles"))
        if not isinstance(records, list):
            return ()
        return tuple(
            RealmRole(
                id=str(record.get("id", "")),
                name=str(record.get("name", "")),
                description=str(record.get("description") or ""),
            )
            for record in records
            if self._mapping(record)
        )

    # --- writing -----------------------------------------------------------

    async def set_enabled(self, user_id: str, enabled: bool) -> None:
        """Switch an account on or off; Keycloak keeps its other fields."""
        await self._call(
            "PUT",
            self._path(f"/users/{self._segment(user_id)}"),
            payload={"enabled": enabled},
        )

    async def grant_role(self, user_id: str, role_name: str) -> bool:
        """Give *user_id* the realm role called *role_name*.

        ``False`` when the realm has no such role; a missing account is an
        error rather than a quiet ``False``, because it is a stale page, not a
        choice the operator made.
        """
        role = await self._role(role_name)
        if role is None:
            return False
        await self._call(
            "POST",
            self._path(self.MAPPINGS_PATH.format(user=self._segment(user_id))),
            payload=[{"id": role.id, "name": role.name}],
        )
        return True

    async def revoke_role(self, user_id: str, role_name: str) -> bool:
        """Take the realm role called *role_name* away from *user_id*.

        ``False`` when the realm has no such role. Keycloak answers a removal
        that changed nothing with success, so a role the account never held is
        not distinguished from one it held.
        """
        role = await self._role(role_name)
        if role is None:
            return False
        await self._call(
            "DELETE",
            self._path(self.MAPPINGS_PATH.format(user=self._segment(user_id))),
            payload=[{"id": role.id, "name": role.name}],
        )
        return True

    # --- internals: one call ----------------------------------------------

    async def _call(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, str | int] | None = None,
        payload: Any = None,
    ) -> Any:
        """Send one admin request, retrying once behind a fresh token on 401."""
        token = await self._access_token()
        response = await self._send(method, path, token=token, params=params, payload=payload)
        if response.status_code == 401:
            token = await self._access_token(stale=token)
            response = await self._send(method, path, token=token, params=params, payload=payload)
        if response.status_code >= 400:
            raise IdentityAdminError(response.status_code, self._explain(response))
        return self._decode(response)

    async def _send(
        self,
        method: str,
        path: str,
        *,
        token: str = "",
        params: Mapping[str, str | int] | None = None,
        payload: Any = None,
        form: Mapping[str, str] | None = None,
    ) -> httpx.Response:
        """One HTTP request; a transport failure becomes the same error type.

        A client injected by a test is used as given and left open; one made
        here is closed again, so a caller never inherits a half-open pool.
        """
        owned = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            return await client.request(
                method,
                f"{self._base_url}{path}",
                params=params,
                json=payload,
                data=form,
                headers=headers,
                timeout=self._timeout,
            )
        except httpx.HTTPError as exc:
            raise IdentityAdminError(0, f"{method} {path}: {exc}"[:200]) from exc
        finally:
            if owned:
                await client.aclose()

    # --- internals: the token ---------------------------------------------

    async def _access_token(self, stale: str = "") -> str:
        """The service account's token, fetched when absent, spent or *stale*.

        The instance lock keeps two simultaneous pages from both signing in;
        the caller that finds a token already fetched (and not the one it knows
        is stale) reuses it.
        """
        async with self._lock:
            if self._token and self._token != stale and time.monotonic() < self._expires_at:
                return self._token
            self._token = ""
            self._expires_at = 0.0
            response = await self._send(
                "POST",
                self.TOKEN_PATH.format(realm=self._realm),
                form={
                    "grant_type": "client_credentials",
                    "client_id": self._client_id,
                    "client_secret": self._client_secret,
                },
            )
            if response.status_code >= 400:
                raise IdentityAdminError(response.status_code, self._explain(response))
            issued = self._decode(response)
            token = issued.get("access_token") if isinstance(issued, dict) else None
            if not isinstance(token, str) or not token:
                raise IdentityAdminError(response.status_code, "token response carried no token")
            lifetime = self._lifetime(issued)
            self._token = token
            self._expires_at = time.monotonic() + max(0.0, lifetime - _TOKEN_SKEW_SECONDS)
            return token

    @staticmethod
    def _lifetime(issued: Mapping[str, Any]) -> float:
        """How many seconds the token is good for, as the issuer counts."""
        seconds = issued.get("expires_in", 60)
        try:
            return float(seconds)
        except (TypeError, ValueError):
            return 60.0

    # --- internals: reading one account -----------------------------------

    async def _user(self, record: Mapping[str, Any]) -> RealmUser:
        """One account with its realm roles filled in."""
        user_id = str(record.get("id", ""))
        return RealmUser(
            id=user_id,
            username=str(record.get("username", "")),
            email=str(record.get("email") or ""),
            enabled=bool(record.get("enabled", False)),
            roles=await self._roles_of(user_id),
        )

    async def _roles_of(self, user_id: str) -> tuple[str, ...]:
        """The names of the realm roles an account carries."""
        records = await self._call(
            "GET", self._path(self.MAPPINGS_PATH.format(user=self._segment(user_id)))
        )
        if not isinstance(records, list):
            return ()
        return tuple(
            str(record["name"])
            for record in records
            if self._mapping(record) and isinstance(record.get("name"), str)
        )

    async def _role(self, name: str) -> RealmRole | None:
        """The realm role called *name*, or ``None`` when the realm has none."""
        for role in await self.roles():
            if role.name == name:
                return role
        return None

    # --- internals: shapes -------------------------------------------------

    def _path(self, suffix: str) -> str:
        """An admin path under this client's realm."""
        return self.ADMIN_PATH.format(realm=self._realm) + suffix

    @staticmethod
    def _segment(value: str) -> str:
        """One path segment, so an id can never introduce a second one."""
        return quote(value, safe="")

    @staticmethod
    def _mapping(record: Any) -> bool:
        """Whether *record* is a JSON object rather than an array or a string."""
        return isinstance(record, Mapping)

    @staticmethod
    def _decode(response: httpx.Response) -> Any:
        """The response body as JSON, or ``None`` when there is none.

        A body that claims to be JSON and is not is a broken answer, not an
        empty one, so it is reported rather than folded into ``None``.
        """
        if not response.content:
            return None
        try:
            return response.json()
        except ValueError as exc:
            raise IdentityAdminError(
                response.status_code, f"malformed JSON: {response.text[:120]}"
            ) from exc

    @staticmethod
    def _explain(response: httpx.Response) -> str:
        """The short reason Keycloak gave for a failure."""
        try:
            body = response.json()
        except ValueError:
            body = None
        if isinstance(body, dict):
            for key in ("errorMessage", "error_description", "error"):
                value = body.get(key)
                if isinstance(value, str) and value:
                    return value[:200]
        text = (response.text or "").strip() or response.reason_phrase or "no detail"
        return text[:200]
