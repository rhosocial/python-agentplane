# tests/scenarios/test_web_delegated.py
"""Web shell contract, run on both tracks.

Same scenarios on Flask (sync) and FastAPI (async):
* issue a link over REST (bearer + scope), view it, submit it, state flips;
* second view/submit answers 410 (one-time link);
* a missing CSRF token is refused before the target runs;
* the target runs through its own Surface (audit fires) -- not by direct call;
* ``spec.web`` actions are mounted and CSRF-checked for writes.
"""

from __future__ import annotations

import re
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from rhosocial.agentplane import (
    AccessConfig,
    ActionContext,
    ActionSpec,
    AuditConfig,
    InMemoryDelegatedLinkStore,
    InMemoryUserDirectory,
    PermissionDenied,
    Principal,
    UsageEntry,
    WebBinding,
    delegated_link_specs,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.security.async_ import (
    AsyncInMemoryUserDirectory,
)
from rhosocial.agentplane.security.delegated.actions.async_ import (
    async_delegated_link_specs,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.shell.web.pages.async_ import AsyncDelegatedPages
from rhosocial.agentplane.shell.web.pages.sync import DelegatedPages
from rhosocial.agentplane.surfaces.async_ import arest_surface
from rhosocial.agentplane.surfaces.sync import rest_surface

SCOPE = "agentplane.delegated:issue"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
BEARER = {"Authorization": "Bearer mcp-token"}


class UpdateCard(Action):
    def run(self, ctx: ActionContext) -> dict[str, Any]:
        CARD_CALLS.append({"who": ctx.input.get("who"), "card": ctx.input.get("card")})
        return {"updated": ctx.input.get("card")}


class AsyncUpdateCard(AsyncAction):
    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        CARD_CALLS.append({"who": ctx.input.get("who"), "card": ctx.input.get("card")})
        return {"updated": ctx.input.get("card")}


class ShowForm(Action):
    def run(self, ctx: ActionContext) -> dict[str, Any]:
        return {"form": "card"}


class SaveCard(Action):
    def run(self, ctx: ActionContext) -> dict[str, Any]:
        SAVED.append(dict(ctx.input))
        return {"saved": True}


CARD_CALLS: list[dict[str, Any]] = []
AUDITS: list[tuple[str, str, bool, str]] = []
SAVED: list[dict[str, Any]] = []


def _sink(action_id: str, subject: str, trace_id: str, ok: bool, code: str) -> None:
    AUDITS.append((action_id, subject, ok, code))


def _usage() -> UsageEntry:
    return UsageEntry(
        purpose="update_card",
        ttl_seconds=60,
        target="card.update",
        param_mapping={"who": "user", "card": "card"},
    )


def _sync_app(step_up: Any = None) -> Flask:
    CARD_CALLS.clear()
    AUDITS.clear()
    SAVED.clear()
    store = InMemoryDelegatedLinkStore(base_url="https://web.example")
    store.register_usage(_usage())
    issue, state, status, purposes = delegated_link_specs(
        store, issue_scope=SCOPE, state_scope=SCOPE
    )
    application = Application(
        title="web-sync",
        settings=None,
        container=Container(),
        actions=(
            MountedAction(spec=issue, surface="rest"),
            MountedAction(spec=state, surface="rest"),
            MountedAction(spec=status, surface="rest"),
            MountedAction(spec=purposes, surface="rest"),
            MountedAction(
                spec=ActionSpec(
                    id="card.update",
                    action=UpdateCard(),
                    track="sync",
                    credential="none",
                ),
                surface="target",
            ),
            MountedAction(
                spec=ActionSpec(
                    id="card.form",
                    action=ShowForm(),
                    track="sync",
                    credential="none",
                    web=WebBinding(path="/card/form", method="GET"),
                ),
                surface="web",
            ),
            MountedAction(
                spec=ActionSpec(
                    id="card.save",
                    action=SaveCard(),
                    track="sync",
                    credential="none",
                    web=WebBinding(path="/card/save", method="POST"),
                ),
                surface="web",
            ),
        ),
        surfaces={
            "rest": rest_surface(
                access=AccessConfig(
                    resolver=InMemoryUserDirectory(
                        {"mcp-token": Principal("mcp", frozenset({SCOPE}))}
                    )
                )
            ),
            "target": rest_surface(audit=AuditConfig(sink=_sink)),
            "web": rest_surface(),
        },
    )
    pages = DelegatedPages(
        store, application.forwarder(), url_prefix="/auth/delegated", step_up=step_up
    )
    app = Flask(__name__)
    application.mount_rest(app)
    application.mount_web(app, delegated=pages)
    return app


def _async_app(step_up: Any = None) -> FastAPI:
    CARD_CALLS.clear()
    AUDITS.clear()
    SAVED.clear()
    store = AsyncInMemoryDelegatedLinkStore(base_url="https://web.example", usages=(_usage(),))
    issue, state, status, purposes = async_delegated_link_specs(
        store, issue_scope=SCOPE, state_scope=SCOPE
    )
    application = AsyncApplication(
        title="web-async",
        settings=None,
        container=AsyncContainer(),
        actions=(
            AsyncMountedAction(spec=issue, surface="rest"),
            AsyncMountedAction(spec=state, surface="rest"),
            AsyncMountedAction(spec=status, surface="rest"),
            AsyncMountedAction(spec=purposes, surface="rest"),
            AsyncMountedAction(
                spec=ActionSpec(
                    id="card.update",
                    action=AsyncUpdateCard(),
                    track="async",
                    credential="none",
                ),
                surface="target",
            ),
        ),
        surfaces={
            "rest": arest_surface(
                access=AccessConfig(
                    resolver=AsyncInMemoryUserDirectory(
                        {"mcp-token": Principal("mcp", frozenset({SCOPE}))}
                    )
                )
            ),
            "target": arest_surface(audit=AuditConfig(sink=_sink)),
        },
    )
    pages = AsyncDelegatedPages(
        store, application.forwarder(), url_prefix="/auth/delegated", step_up=step_up
    )
    app = FastAPI()
    application.mount_rest(app)
    application.mount_web(app, delegated=pages)
    return app


def _json(response: Any) -> Any:
    """Flask exposes ``.json`` as a property; httpx as a method."""
    value = response.json
    return value() if callable(value) else value


def _issue(client: Any) -> str:
    response = client.post(
        "/auth/delegated-links",
        json={"purpose": "update_card", "subject": "alice", "card": "4111"},
        headers=BEARER,
    )
    assert response.status_code == 200, response.text
    return _json(response)["uuid"]


def _state(client: Any, token: str) -> str:
    response = client.get(f"/auth/delegated-links/{token}/state", headers=BEARER)
    assert response.status_code == 200, response.text
    return _json(response)["state"]


def _csrf(html: str) -> str:
    match = CSRF_RE.search(html)
    assert match is not None
    return match.group(1)


def _assert_full_flow(client: Any) -> None:
    token = _issue(client)
    assert _state(client, token) == "pending"

    view = client.get(f"/auth/delegated/{token}")
    assert view.status_code == 200
    html = view.get_data(as_text=True) if hasattr(view, "get_data") else view.text
    assert "update_card" in html
    csrf = _csrf(html)

    submit = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})
    assert submit.status_code == 200, submit.text
    assert CARD_CALLS == [{"who": "alice", "card": "4111"}]
    assert AUDITS == [("card.update", "anonymous", True, "ok")]
    assert _state(client, token) == "completed"

    assert client.get(f"/auth/delegated/{token}").status_code == 410
    assert client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf}).status_code == 410


def _assert_csrf_refused(client: Any) -> None:
    token = _issue(client)
    client.get(f"/auth/delegated/{token}")  # sets the cookie
    response = client.post(f"/auth/delegated/{token}", data={})
    assert response.status_code == 403
    assert CARD_CALLS == []
    assert _state(client, token) == "pending"


def _assert_bearer_required(client: Any) -> None:
    response = client.post("/auth/delegated-links", json={"purpose": "update_card"})
    assert response.status_code == 401


def test_flask_full_flow() -> None:
    _assert_full_flow(_sync_app().test_client())


def test_flask_csrf_refused() -> None:
    _assert_csrf_refused(_sync_app().test_client())


def test_flask_bearer_required() -> None:
    _assert_bearer_required(_sync_app().test_client())


def test_flask_web_action_and_csrf() -> None:
    client = _sync_app().test_client()
    form = client.get("/card/form")
    assert form.status_code == 200
    csrf = re.search(r"csrf_token=([^;]+)", form.headers["Set-Cookie"]).group(1)

    refused = client.post("/card/save", data={"value": "x"})
    assert refused.status_code == 403
    assert SAVED == []

    accepted = client.post("/card/save", data={"csrf_token": csrf, "value": "x"})
    assert accepted.status_code == 200
    assert SAVED == [{"csrf_token": csrf, "value": "x"}]


def _body(response: Any) -> str:
    return response.get_data(as_text=True) if hasattr(response, "get_data") else response.text


def _assert_step_up_refuses_once_then_accepts(client: Any) -> None:
    token = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))

    refused = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})
    assert refused.status_code == 403
    assert CARD_CALLS == []
    assert _state(client, token) == "pending"

    accepted = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})
    assert accepted.status_code == 200
    assert CARD_CALLS == [{"who": "alice", "card": "4111"}]
    assert _state(client, token) == "completed"


def test_flask_step_up_refuses_once_then_accepts() -> None:
    attempts: list[int] = []

    def step_up(ctx: ActionContext) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionDenied("stronger authentication required")

    _assert_step_up_refuses_once_then_accepts(_sync_app(step_up=step_up).test_client())
    assert len(attempts) == 2


def test_fastapi_step_up_refuses_once_then_accepts() -> None:
    attempts: list[int] = []

    async def step_up(ctx: ActionContext) -> None:
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionDenied("stronger authentication required")

    _assert_step_up_refuses_once_then_accepts(TestClient(_async_app(step_up=step_up)))
    assert len(attempts) == 2


def test_fastapi_full_flow() -> None:
    _assert_full_flow(TestClient(_async_app()))


def test_fastapi_csrf_refused() -> None:
    _assert_csrf_refused(TestClient(_async_app()))


def test_fastapi_bearer_required() -> None:
    _assert_bearer_required(TestClient(_async_app()))


def test_flask_rejects_async_application() -> None:
    from rhosocial.agentplane.shell.web.flask import mount

    with pytest.raises(TypeError):
        mount(_async_application(), Flask(__name__))


def _async_application() -> Any:
    from rhosocial.agentplane.application.async_ import AsyncApplication

    return AsyncApplication(
        title="t",
        settings=None,
        container=AsyncContainer(),
        actions=(),
        surfaces={},
    )


def test_flask_step_up_redirects_instead_of_showing_a_403() -> None:
    from urllib.parse import quote

    from rhosocial.agentplane import ReauthenticationRequired

    def step_up(ctx: ActionContext) -> None:
        raise ReauthenticationRequired(
            "fresh sign-in required",
            redirect_url="https://app.example/auth/step-up",
        )

    client = _sync_app(step_up=step_up).test_client()
    token = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))

    response = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})

    assert response.status_code == 303
    location = response.headers["location"]
    assert location.startswith("https://app.example/auth/step-up?next=")
    assert quote(f"/auth/delegated/{token}", safe="") in location


def test_fastapi_step_up_redirects_instead_of_showing_a_403() -> None:
    from rhosocial.agentplane import ReauthenticationRequired

    async def step_up(ctx: ActionContext) -> None:
        raise ReauthenticationRequired(
            "fresh sign-in required",
            redirect_url="https://app.example/auth/step-up",
        )

    client = TestClient(_async_app(step_up=step_up), follow_redirects=False)
    token = _issue(client)
    csrf = _csrf(client.get(f"/auth/delegated/{token}").text)

    response = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})

    assert response.status_code == 303
    assert response.headers["location"].startswith(
        "https://app.example/auth/step-up?next="
    )
