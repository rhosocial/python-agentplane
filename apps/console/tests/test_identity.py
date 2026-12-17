# apps/console/tests/test_identity.py

"""The console's Keycloak admin client, against a stand-in realm.

Nothing here reaches Keycloak: a ``MockTransport`` answers the Admin API's
shapes and records what was asked, so the client's own behaviour — the token it
keeps, the calls it sends, the failure it reports — is what is under test. The
console is a separate distribution that the framework's virtual environment
does not install, hence the source root on ``sys.path``.
"""

from __future__ import annotations

import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pytest

_CONSOLE_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_CONSOLE_SRC) not in sys.path:
    sys.path.insert(0, str(_CONSOLE_SRC))

from rhosocial.agentplane_console.identity import (  # noqa: E402
    IdentityAdminError,
    KeycloakAdmin,
    RealmRole,
    RealmUser,
)


@dataclass(frozen=True)
class Call:
    """One request the client sent, as the realm saw it."""

    method: str
    path: str
    params: dict[str, str]
    body: Any
    token: str


@dataclass
class Realm:
    """A stand-in Keycloak realm that records calls and answers like the API.

    ``reject`` holds tokens the realm has stopped accepting; the next admin
    request carrying one gets a 401 and the entry is dropped, which is how a
    restarted realm looks from the client's side.
    """

    name: str = "test"
    expires_in: int = 300
    users: list[dict[str, Any]] = field(default_factory=list)
    roles: list[dict[str, Any]] = field(default_factory=list)
    mappings: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    reject: set[str] = field(default_factory=set)
    failure: tuple[int, str] | None = None
    calls: list[Call] = field(default_factory=list)
    issued: int = 0

    # --- the transport -----------------------------------------------------

    def admin(self, **overrides: Any) -> KeycloakAdmin:
        """A client wired to this realm."""
        return KeycloakAdmin(
            base_url="https://keycloak.test",
            realm=self.name,
            client_id="console",
            client_secret="s3cret",
            client=httpx.AsyncClient(transport=httpx.MockTransport(self.handle)),
            **overrides,
        )

    def handle(self, request: httpx.Request) -> httpx.Response:
        """Answer one request, recording it first."""
        token = request.headers.get("Authorization", "").removeprefix("Bearer ")
        self.calls.append(
            Call(
                method=request.method,
                path=unquote(request.url.path),
                params=dict(request.url.params),
                body=self._body(request),
                token=token,
            )
        )
        if request.url.path == f"/realms/{self.name}/protocol/openid-connect/token":
            return self._token(request)
        return self._admin(request, token)

    def _token(self, request: httpx.Request) -> httpx.Response:
        """Hand out a token when the service account's credentials are right."""
        form = dict(httpx.QueryParams(request.content.decode("utf-8")))
        granted = (
            form.get("grant_type"),
            form.get("client_id"),
            form.get("client_secret"),
        )
        if granted != ("client_credentials", "console", "s3cret"):
            return httpx.Response(401, json={"error": "unauthorized_client"})
        self.issued += 1
        return httpx.Response(
            200,
            json={"access_token": f"token-{self.issued}", "expires_in": self.expires_in},
        )

    def _admin(self, request: httpx.Request, token: str) -> httpx.Response:
        """Answer one admin call, in the shapes the client consumes."""
        if not token.startswith("token-") or token in self.reject:
            self.reject.discard(token)
            return httpx.Response(401, json={"error": "invalid_token"})
        if self.failure is not None:
            status, reason = self.failure
            return httpx.Response(status, json={"errorMessage": reason})

        suffix = request.url.path.removeprefix(f"/admin/realms/{self.name}")
        parts = [part for part in suffix.split("/") if part]
        if parts == ["roles"] and request.method == "GET":
            return httpx.Response(200, json=self.roles)
        if parts == ["users"] and request.method == "GET":
            return httpx.Response(200, json=self.users)
        if len(parts) == 2 and parts[0] == "users":
            known = {user["id"] for user in self.users}
            if parts[1] not in known:
                return httpx.Response(404, json={"errorMessage": f"User not found: {parts[1]}"})
            if request.method == "PUT":
                return httpx.Response(204)
            return httpx.Response(404, json={"errorMessage": f"No such endpoint: {suffix}"})
        if len(parts) == 4 and parts[0] == "users" and parts[2:] == ["role-mappings", "realm"]:
            if request.method == "GET":
                return httpx.Response(200, json=self.mappings.get(parts[1], []))
            if request.method in ("POST", "DELETE"):
                return httpx.Response(204)
        return httpx.Response(404, json={"errorMessage": f"No such endpoint: {suffix}"})

    @staticmethod
    def _body(request: httpx.Request) -> Any:
        """The request body as the test would read it."""
        raw = request.read()
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8")

    # --- what the client asked --------------------------------------------

    def admin_calls(self) -> list[Call]:
        """Everything except the token exchange."""
        return [call for call in self.calls if not call.path.endswith("/openid-connect/token")]

    def token_calls(self) -> list[Call]:
        """The sign-ins, in order."""
        return [call for call in self.calls if call.path.endswith("/openid-connect/token")]

    def writes(self) -> list[Call]:
        """The admin calls that changed something."""
        return [call for call in self.admin_calls() if call.method != "GET"]


@dataclass
class Seeded:
    """One realm with two accounts, two roles and one grant."""

    realm: Realm
    users: list[dict[str, Any]]
    roles: list[dict[str, Any]]

    @classmethod
    def build(cls) -> Seeded:
        """A realm shaped like the one the console administers."""
        roles = [
            {"id": "role-admin", "name": "admin", "description": "administrator"},
            {"id": "role-viewer", "name": "viewer", "description": ""},
        ]
        users = [
            {
                "id": "user-alice",
                "username": "alice",
                "email": "alice@example.test",
                "enabled": True,
            },
            {
                "id": "user-bob",
                "username": "bob",
                "email": "bob@example.test",
                "enabled": False,
            },
        ]
        realm = Realm(
            users=users,
            roles=roles,
            mappings={"user-alice": [roles[0]]},
        )
        return cls(realm=realm, users=users, roles=roles)


# --- the token ---------------------------------------------------------------


async def test_the_token_is_fetched_once_and_reused() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    await admin.roles()
    await admin.roles()

    assert len(seeded.realm.token_calls()) == 1
    assert len(seeded.realm.admin_calls()) == 2
    assert {call.token for call in seeded.realm.admin_calls()} == {"token-1"}


async def test_a_401_is_answered_with_a_fresh_token_and_the_call_retried() -> None:
    seeded = Seeded.build()
    seeded.realm.reject.add("token-1")
    admin = seeded.realm.admin()

    roles = await admin.roles()

    assert [role.name for role in roles] == ["admin", "viewer"]
    assert len(seeded.realm.token_calls()) == 2
    assert [call.token for call in seeded.realm.admin_calls()] == ["token-1", "token-2"]


async def test_a_repeated_401_is_reported_rather_than_retried_forever() -> None:
    seeded = Seeded.build()
    seeded.realm.reject.update({"token-1", "token-2"})
    admin = seeded.realm.admin()

    with pytest.raises(IdentityAdminError) as raised:
        await admin.roles()

    assert raised.value.status == 401
    assert len(seeded.realm.admin_calls()) == 2
    assert len(seeded.realm.token_calls()) == 2


async def test_a_token_that_expires_inside_the_skew_is_fetched_again() -> None:
    seeded = Seeded.build()
    seeded.realm.expires_in = 5
    admin = seeded.realm.admin()

    await admin.roles()
    await admin.roles()

    assert len(seeded.realm.token_calls()) == 2


# --- reading -----------------------------------------------------------------


async def test_users_are_parsed_and_carry_their_realm_roles() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    users = await admin.users()

    assert users == (
        RealmUser(
            id="user-alice",
            username="alice",
            email="alice@example.test",
            enabled=True,
            roles=("admin",),
        ),
        RealmUser(
            id="user-bob",
            username="bob",
            email="bob@example.test",
            enabled=False,
        ),
    )


async def test_users_send_the_search_window_to_keycloak() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    await admin.users("ali", first=50, limit=25)

    listing = seeded.realm.admin_calls()[0]
    assert listing.params == {"first": "50", "max": "25", "search": "ali"}
    assert listing.path == "/admin/realms/test/users"


async def test_a_blank_search_is_left_out_of_the_query() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    await admin.users()

    assert seeded.realm.admin_calls()[0].params == {"first": "0", "max": "50"}


async def test_roles_are_parsed_with_an_empty_description_when_absent() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    roles = await admin.roles()

    assert roles == (
        RealmRole(id="role-admin", name="admin", description="administrator"),
        RealmRole(id="role-viewer", name="viewer"),
    )
    assert seeded.realm.admin_calls()[0].path == "/admin/realms/test/roles"


# --- writing -----------------------------------------------------------------


async def test_set_enabled_puts_the_flag_alone() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    await admin.set_enabled("user-bob", True)

    (call,) = seeded.realm.writes()
    assert (call.method, call.path) == ("PUT", "/admin/realms/test/users/user-bob")
    assert call.body == {"enabled": True}


async def test_grant_role_posts_the_mapping() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    assert await admin.grant_role("user-bob", "viewer") is True

    (call,) = seeded.realm.writes()
    assert (call.method, call.path) == (
        "POST",
        "/admin/realms/test/users/user-bob/role-mappings/realm",
    )
    assert call.body == [{"id": "role-viewer", "name": "viewer"}]


async def test_revoke_role_deletes_the_mapping() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    assert await admin.revoke_role("user-alice", "admin") is True

    (call,) = seeded.realm.writes()
    assert (call.method, call.path) == (
        "DELETE",
        "/admin/realms/test/users/user-alice/role-mappings/realm",
    )
    assert call.body == [{"id": "role-admin", "name": "admin"}]


async def test_an_unknown_role_changes_nothing() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    assert await admin.grant_role("user-bob", "absent") is False
    assert await admin.revoke_role("user-bob", "absent") is False

    assert seeded.realm.writes() == []


# --- failures ----------------------------------------------------------------


async def test_a_server_error_raises_with_its_status_and_reason() -> None:
    seeded = Seeded.build()
    seeded.realm.failure = (500, "realm is read-only")
    admin = seeded.realm.admin()

    with pytest.raises(IdentityAdminError) as raised:
        await admin.roles()

    assert raised.value.status == 500
    assert raised.value.message == "realm is read-only"


async def test_a_missing_account_is_reported_not_treated_as_no_change() -> None:
    seeded = Seeded.build()
    admin = seeded.realm.admin()

    with pytest.raises(IdentityAdminError) as raised:
        await admin.set_enabled("user-ghost", False)

    assert raised.value.status == 404
    assert "user-ghost" in raised.value.message


async def test_a_failed_connection_is_reported_without_a_status() -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    admin = KeycloakAdmin(
        base_url="https://keycloak.test",
        realm="test",
        client_id="console",
        client_secret="s3cret",
        client=httpx.AsyncClient(transport=httpx.MockTransport(refuse)),
    )

    with pytest.raises(IdentityAdminError) as raised:
        await admin.roles()

    assert raised.value.status == 0
    assert "connection refused" in raised.value.message


async def test_a_bad_service_account_is_reported() -> None:
    seeded = Seeded.build()
    admin = KeycloakAdmin(
        base_url="https://keycloak.test",
        realm="test",
        client_id="console",
        client_secret="wrong",
        client=httpx.AsyncClient(transport=httpx.MockTransport(seeded.realm.handle)),
    )

    with pytest.raises(IdentityAdminError) as raised:
        await admin.roles()

    assert raised.value.status == 401
    assert seeded.realm.admin_calls() == []
