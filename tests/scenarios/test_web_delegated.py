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
from rhosocial.agentplane.shell.web.assets import AgentplaneAssets
from rhosocial.agentplane.shell.web.pages.async_ import AsyncDelegatedPages
from rhosocial.agentplane.shell.web.pages.sync import DelegatedPages
from rhosocial.agentplane.surfaces.async_ import arest_surface
from rhosocial.agentplane.surfaces.sync import rest_surface

SCOPE = "agentplane.delegated:issue"
CSRF_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
BEARER = {"Authorization": "Bearer mcp-token"}
SCRIPT_NAME = "delegated.js"
SCRIPT_SRC = f"/static/agentplane/{SCRIPT_NAME}"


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


class FetchSecret(Action):
    def run(self, ctx: ActionContext) -> dict[str, Any]:
        SECRET_CALLS.append(dict(ctx.input))
        return {"secret": ctx.input.get("secret")}


class AsyncFetchSecret(AsyncAction):
    async def run(self, ctx: ActionContext) -> dict[str, Any]:
        SECRET_CALLS.append(dict(ctx.input))
        return {"secret": ctx.input.get("secret")}


class SaveCard(Action):
    def run(self, ctx: ActionContext) -> dict[str, Any]:
        SAVED.append(dict(ctx.input))
        return {"saved": True}


CARD_CALLS: list[dict[str, Any]] = []
SECRET_CALLS: list[dict[str, Any]] = []
AUDITS: list[tuple[str, str, bool, str]] = []
SAVED: list[dict[str, Any]] = []


def _sink(action_id: str, subject: str, trace_id: str, ok: bool, code: str) -> None:
    AUDITS.append((action_id, subject, ok, code))


def _usage() -> UsageEntry:
    return UsageEntry(
        purpose="update_card",
        ttl_seconds=60,
        target="card.update",
        subject_binding=False,
        param_mapping={"who": "user", "card": "card"},
    )


def _payload_usage() -> UsageEntry:
    """A purpose whose answer is a one-time payload."""
    return UsageEntry(
        purpose="fetch_secret",
        ttl_seconds=60,
        target="secret.fetch",
        subject_binding=False,
        param_mapping={"who": "user", "secret": "secret"},
        result_mode="payload",
    )


def _reset() -> None:
    CARD_CALLS.clear()
    SECRET_CALLS.clear()
    AUDITS.clear()
    SAVED.clear()


def _sync_app(step_up: Any = None) -> Flask:
    _reset()
    store = InMemoryDelegatedLinkStore(base_url="https://web.example")
    store.register_usage(_usage())
    store.register_usage(_payload_usage())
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
                    id="secret.fetch",
                    action=FetchSecret(),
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
    _reset()
    store = AsyncInMemoryDelegatedLinkStore(
        base_url="https://web.example", usages=(_usage(), _payload_usage())
    )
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
            AsyncMountedAction(
                spec=ActionSpec(
                    id="secret.fetch",
                    action=AsyncFetchSecret(),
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


def _issue(client: Any, purpose: str = "update_card", fields: dict[str, Any] | None = None) -> str:
    body: dict[str, Any] = {"purpose": purpose, "subject": "alice"}
    body.update(fields if fields is not None else {"card": "4111"})
    response = client.post(
        "/auth/delegated-links",
        json=body,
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

    # A resubmit after redemption reads the state it reached; it neither
    # decides again nor runs the target again, and it is not a 410.
    again = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf})
    assert again.status_code == 200, again.text
    assert CARD_CALLS == [{"who": "alice", "card": "4111"}]
    assert _state(client, token) == "completed"
    assert "Action completed" in _body(again)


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
    assert response.headers["location"].startswith("https://app.example/auth/step-up?next=")


# --- the in-place JSON answer (what the page's fetch reads) -------------------

#: The keys the page script may rely on; all of them are always present.
JSON_KEYS = {
    "state",
    "decision",
    "error_code",
    "error_message",
    "purpose",
    "redirect",
    "csrf_token",
    "note",
}
JSON_HEADERS = {"Accept": "application/json"}


def _test_client(factory: Any) -> Any:
    app = factory()
    return app.test_client() if isinstance(app, Flask) else TestClient(app)


def _assert_json_success(client: Any) -> None:
    token = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))

    response = client.post(
        f"/auth/delegated/{token}", data={"csrf_token": csrf}, headers=JSON_HEADERS
    )

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/json")
    payload = _json(response)
    assert JSON_KEYS <= set(payload)
    assert payload["state"] == "completed"
    assert payload["decision"] == "approve"
    assert payload["purpose"] == "update_card"
    assert payload["error_code"] is None
    assert payload["redirect"] is None
    assert CARD_CALLS == [{"who": "alice", "card": "4111"}]

    # Resubmitting is an idempotent read: same answer, one execution.
    again = client.post(
        f"/auth/delegated/{token}",
        data={"csrf_token": csrf, "decision": "deny"},
        headers=JSON_HEADERS,
    )
    assert again.status_code == 200, again.text
    assert _json(again)["state"] == "completed"
    assert CARD_CALLS == [{"who": "alice", "card": "4111"}]
    assert _state(client, token) == "completed"

    # ``none`` mode still answers a result read with the state, not a 410.
    result = client.get(f"/auth/delegated/{token}/result", headers=JSON_HEADERS)
    assert result.status_code == 200, result.text
    read = _json(result)
    assert read["state"] == "completed"
    assert read["note"] == "This purpose does not return a result."
    assert "result" not in read


def _assert_json_deny(client: Any) -> None:
    token = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))

    response = client.post(
        f"/auth/delegated/{token}",
        data={"csrf_token": csrf, "decision": "deny"},
        headers=JSON_HEADERS,
    )

    assert response.status_code == 200, response.text
    payload = _json(response)
    assert payload["state"] == "denied"
    assert payload["decision"] == "deny"
    assert CARD_CALLS == []
    assert _state(client, token) == "denied"


def _assert_json_csrf_refused(client: Any) -> None:
    token = _issue(client)
    client.get(f"/auth/delegated/{token}")  # issues the cookie

    response = client.post(f"/auth/delegated/{token}", data={}, headers=JSON_HEADERS)

    assert response.status_code == 403, response.text
    payload = _json(response)
    assert set(payload) == JSON_KEYS
    assert payload["state"] == "failed"
    assert payload["error_code"] == "forbidden"
    assert payload["error_message"] == "CSRF token missing or mismatched."
    assert CARD_CALLS == []
    assert _state(client, token) == "pending"


def _assert_json_invalid_link(client: Any) -> None:
    # A valid cookie first: CSRF is checked before a link is looked up.
    issued = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{issued}")))
    response = client.post(
        "/auth/delegated/not-a-link", data={"csrf_token": csrf}, headers=JSON_HEADERS
    )

    assert response.status_code == 410, response.text
    payload = _json(response)
    assert payload["state"] == "invalid"
    assert payload["error_code"] == "delegation.invalid"
    assert payload["purpose"] is None


def _assert_json_result_is_one_time(client: Any) -> None:
    token = _issue(client, "fetch_secret", {"secret": "s3"})
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))
    done = client.post(f"/auth/delegated/{token}", data={"csrf_token": csrf}, headers=JSON_HEADERS)
    assert done.status_code == 200, done.text
    assert _json(done)["result"] == {"secret": "s3"}

    first = client.get(f"/auth/delegated/{token}/result", headers=JSON_HEADERS)
    assert first.status_code == 200, first.text
    assert _json(first)["result"] == {"secret": "s3"}

    second = client.get(f"/auth/delegated/{token}/result", headers=JSON_HEADERS)
    assert second.status_code == 200, second.text
    read = _json(second)
    assert "result" not in read
    assert read["state"] == "completed"
    assert read["note"].startswith("This result could be read once")


def _assert_json_step_up(client: Any) -> None:
    from urllib.parse import quote

    token = _issue(client)
    csrf = _csrf(_body(client.get(f"/auth/delegated/{token}")))

    response = client.post(
        f"/auth/delegated/{token}", data={"csrf_token": csrf}, headers=JSON_HEADERS
    )

    assert response.status_code == 403, response.text
    payload = _json(response)
    assert payload["state"] == "failed"
    assert payload["error_code"] == "reauthentication_required"
    assert payload["redirect"].startswith("https://app.example/auth/step-up?next=")
    assert quote(f"/auth/delegated/{token}", safe="") in payload["redirect"]
    assert CARD_CALLS == []
    assert _state(client, token) == "pending"


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_sync_app, id="flask"),
        pytest.param(_async_app, id="fastapi"),
    ],
)
def test_json_success_is_one_page_and_idempotent(factory: Any) -> None:
    _assert_json_success(_test_client(factory))


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_sync_app, id="flask"),
        pytest.param(_async_app, id="fastapi"),
    ],
)
def test_json_deny_is_terminal(factory: Any) -> None:
    _assert_json_deny(_test_client(factory))


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_sync_app, id="flask"),
        pytest.param(_async_app, id="fastapi"),
    ],
)
def test_json_csrf_refusal(factory: Any) -> None:
    _assert_json_csrf_refused(_test_client(factory))


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_sync_app, id="flask"),
        pytest.param(_async_app, id="fastapi"),
    ],
)
def test_json_invalid_link_is_a_410(factory: Any) -> None:
    _assert_json_invalid_link(_test_client(factory))


@pytest.mark.parametrize(
    "factory",
    [
        pytest.param(_sync_app, id="flask"),
        pytest.param(_async_app, id="fastapi"),
    ],
)
def test_json_payload_result_is_one_time(factory: Any) -> None:
    _assert_json_result_is_one_time(_test_client(factory))


def test_flask_json_step_up_returns_a_redirect_url() -> None:
    from rhosocial.agentplane import ReauthenticationRequired

    def step_up(ctx: ActionContext) -> None:
        raise ReauthenticationRequired(
            "fresh sign-in required",
            redirect_url="https://app.example/auth/step-up",
        )

    _assert_json_step_up(_sync_app(step_up=step_up).test_client())


def test_fastapi_json_step_up_returns_a_redirect_url() -> None:
    from rhosocial.agentplane import ReauthenticationRequired

    async def step_up(ctx: ActionContext) -> None:
        raise ReauthenticationRequired(
            "fresh sign-in required",
            redirect_url="https://app.example/auth/step-up",
        )

    _assert_json_step_up(TestClient(_async_app(step_up=step_up)))


# --- the page itself (static render: no browser, no login) --------------------


def _script(name: str = SCRIPT_NAME) -> str:
    """The shipped script, read from disk: the page only references it."""
    return (AgentplaneAssets.DIRECTORY / name).read_text(encoding="utf-8")


def _script_tag() -> str:
    return f'<script src="{SCRIPT_SRC}" defer></script>'


def _render_view(locale: str = "en") -> str:
    from rhosocial.agentplane.shell.web.base import environment

    return (
        environment()
        .get_template("delegated_view.html")
        .render(
            purpose="update_card",
            expires_at="2026-12-16T12:48:00+00:00",
            fields={"card": "4111"},
            reason_labels=(),
            form_path="/auth/delegated/abc",
            csrf_field="csrf_token",
            csrf_token="csrf-value",
            locale=locale,
        )
    )


def test_the_confirmation_page_answers_in_place() -> None:
    html = _render_view()

    # The form keeps a real action for the no-JS fallback, and is claimed by
    # the script so its submit is answered without navigating.
    assert 'method="post"' in html
    assert "data-delegated-form" in html
    # The script is one static file, so a strict `script-src 'self'` is
    # possible; the page itself carries no inline code.
    assert _script_tag() in html
    body = _script()
    assert "fetch(" in body
    assert '"Accept": "application/json"' in body
    # The CSRF field is still posted, and the answer lands in the page.
    assert 'name="csrf_token" value="csrf-value"' in html
    assert "data-delegated-status" in html
    assert "data-delegated-messages" in html
    # A reader without JavaScript is told what changes, and the form still works.
    assert "<noscript>" in html


def test_the_only_navigation_is_the_step_up_redirect() -> None:
    body = _script()

    assert body.count("location.assign") == 1
    assert "window.location.assign(data.redirect)" in body
    assert "location.reload" not in body


def test_every_page_states_its_expiry_as_a_utc_time_element() -> None:
    for html in (_render_view(), _render_window()):
        # The attribute is the instant; the sentence is the fallback.
        assert '<time datetime="2026-12-16T12:48:00+00:00">' in html
        # The shared script turns it into the reader's zone.
        assert _script_tag() in html
    assert "Intl.DateTimeFormat" in _script()


def test_the_page_follows_the_reading_direction() -> None:
    assert 'dir="rtl"' in _render_view("ar")
    assert 'dir="ltr"' in _render_view("en")


def _render_window(locale: str = "en", *, uses: int = 1, max_uses: int | None = 5) -> str:
    from rhosocial.agentplane.shell.web.base import environment

    return (
        environment()
        .get_template("delegated_window.html")
        .render(
            purpose="manage_access",
            expires_at="2026-12-16T12:48:00+00:00",
            fields={"repository": "alice/one"},
            uses=uses,
            max_uses=max_uses,
            note="4 uses left",
            form_path="/auth/delegated/window",
            csrf_field="csrf_token",
            csrf_token="csrf-value",
            locale=locale,
            message=None,
            result=None,
        )
    )


def test_the_window_page_answers_in_place_and_stays_reusable() -> None:
    html = _render_window()

    assert "data-delegated-form" in html
    # The script treats a completed use as one use, not as the end of the page.
    assert 'data-window="yes"' in html
    assert "data-delegated-messages" in html
    assert "data-delegated-status" in html
    # The markup itself does not put the page in a terminal state: only the
    # script does, when the server answers expired/invalid.
    assert "data-delegated-settled" not in html
    assert "data-delegated-settled" in _script()


def test_the_window_page_reports_the_link_fields_instead_of_asking() -> None:
    html = _render_window()

    # The link named the repository; the page reports it as context.
    assert "<dt>repository</dt>" in html
    assert "alice/one" in html
    # Nothing on this page names a destination: the CSRF field is the only input.
    assert html.count("<input") == 1
    assert '<input name="repository"' not in html
    assert 'name="operation"' not in html


def test_the_window_sentence_states_its_use_budget() -> None:
    html = _render_window(uses=2, max_uses=5)

    assert "It allows 5 uses; 2 used so far." in html


def test_both_pages_share_one_script_and_one_set_of_messages() -> None:
    view = _render_view()
    window = _render_window()

    # One implementation of the submission, loaded by both pages from the same
    # URL: no page carries its own copy of it.
    tag = _script_tag()
    assert view.count(tag) == 1
    assert window.count(tag) == 1

    body = _script()
    assert "WINDOW_TERMINAL" in body
    assert body.count("form[data-delegated-form]") >= 1
    # Navigation is the step-up redirect only.
    assert body.count("location.assign") == 1
    # Applications extend it by listening to the event it dispatches, and the
    # event carries the sentence and its kind.
    assert "delegated:settled" in body
    assert "message: message" in body
    # Submission is delegated at the document, so a form swapped in later by an
    # application still works without being bound again.
    assert 'document.addEventListener("submit"' in body
    # Both pages read their sentences from the same rendered block.
    assert view.count("<template data-delegated-messages>") == 1
    assert window.count("<template data-delegated-messages>") == 1


def test_the_script_carries_no_human_copy() -> None:
    html = _render_view()

    for sentence in ("Done.", "The request could not be completed.", "This link has expired"):
        assert sentence not in _script()
    # The catalogue is where those sentences belong.
    assert "Done. The action was carried out." in html
    assert "The request could not be completed." in html


def test_the_shipped_script_is_one_known_url() -> None:
    assert AgentplaneAssets.url(SCRIPT_NAME) == SCRIPT_SRC
    assert (AgentplaneAssets.DIRECTORY / SCRIPT_NAME).is_file()


def test_no_template_carries_an_inline_script() -> None:
    from rhosocial.agentplane.shell.web.base import TEMPLATES_DIR

    checked = 0
    for path in sorted(TEMPLATES_DIR.glob("*.html")):
        text = path.read_text(encoding="utf-8")
        for tag in re.findall(r"<script\b[^>]*>", text):
            assert "src=" in tag, f"{path.name} carries an inline script: {tag}"
            checked += 1
    # The two delegated pages are the ones that need one.
    assert checked >= 2


@pytest.mark.parametrize(
    "state",
    ["approved", "denied", "completed", "failed", "expired", "invalid"],
)
def test_the_terminal_page_explains_every_state(state: str) -> None:
    from rhosocial.agentplane.shell.web.base import environment

    html = (
        environment()
        .get_template("delegated_terminal.html")
        .render(
            state=state,
            purpose="update_card",
            decision="approve",
            error_code=None,
            error_message=None,
            result="",
            note="",
            locale="en",
        )
    )

    assert "<main>" in html
    assert "href" not in html  # nothing to click back into a consumed link
