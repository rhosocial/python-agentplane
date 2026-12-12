# tests/unit/test_hmac_access.py
"""Callback (webhook) admission: HMAC over the raw body, before the action."""

from __future__ import annotations

import hashlib
import hmac
from typing import Any

from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from rhosocial.agentplane import AccessConfig, ActionSpec, Principal, RestBinding
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.features.async_.access import AsyncAccessFeature
from rhosocial.agentplane.surfaces.async_ import AsyncSurface
from rhosocial.agentplane.surfaces.sync import webhook_surface

SECRET = "hook-secret"
DELIVER_SCOPE = "ghat.webhooks:deliver"
CALLS: list[dict[str, Any]] = []


def _sign(payload: bytes) -> str:
    digest = hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


class _SyncVerifier:
    def verify(self, *, payload: bytes, signature: str, headers: dict) -> Principal | None:
        if not hmac.compare_digest(_sign(payload), signature):
            return None
        return Principal("github", frozenset({DELIVER_SCOPE}))


class _AsyncVerifier:
    async def verify(self, *, payload: bytes, signature: str, headers: dict) -> Principal | None:
        if not hmac.compare_digest(_sign(payload), signature):
            return None
        return Principal("github", frozenset({DELIVER_SCOPE}))


class _Delivery(Action):
    def run(self, ctx):
        CALLS.append(dict(ctx.input or {}))
        return {"status": "processed"}


class _AsyncDelivery(AsyncAction):
    async def run(self, ctx):
        CALLS.append(dict(ctx.input or {}))
        return {"status": "processed"}


def _spec(track: str) -> ActionSpec:
    action = _Delivery() if track == "sync" else _AsyncDelivery()
    return ActionSpec(
        id="webhook.deliver",
        action=action,
        track=track,
        scopes=frozenset({DELIVER_SCOPE}),
        credential="required",
        surfaces=frozenset({"rest"}),
        rest=RestBinding(path="/webhooks/github", method="POST"),
    )


def _flask_client(verifier: Any) -> Any:
    application = Application(
        title="webhook",
        settings=None,
        container=Container(),
        actions=(MountedAction(spec=_spec("sync"), surface="webhook"),),
        surfaces={
            "webhook": webhook_surface(
                access=AccessConfig(credential="hmac", hmac_verifier=verifier)
            )
        },
    )
    app = Flask(__name__)
    application.mount_rest(app)
    return app.test_client()


def _fastapi_client(verifier: Any) -> TestClient:
    application = AsyncApplication(
        title="webhook",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=_spec("async"), surface="webhook"),),
        surfaces={
            "webhook": AsyncSurface(
                "webhook",
                (AsyncAccessFeature(AccessConfig(credential="hmac", hmac_verifier=verifier)),),
            )
        },
    )
    app = FastAPI()
    application.mount_rest(app)
    return TestClient(app)


def test_flask_valid_signature_runs_the_action() -> None:
    CALLS.clear()
    client = _flask_client(_SyncVerifier())
    body = b'{"repository": {"full_name": "acme/demo"}}'
    response = client.post(
        "/webhooks/github",
        data=body,
        headers={"X-Hub-Signature-256": _sign(body), "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert CALLS == [{"repository": {"full_name": "acme/demo"}}]


def test_flask_bad_signature_is_401_and_runs_nothing() -> None:
    CALLS.clear()
    client = _flask_client(_SyncVerifier())
    response = client.post(
        "/webhooks/github",
        data=b"{}",
        headers={"X-Hub-Signature-256": "sha256=deadbeef", "Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert response.get_json()["error"]["code"] == "unauthorized"
    assert CALLS == []


def test_flask_without_a_verifier_refuses() -> None:
    CALLS.clear()
    client = _flask_client(None)
    response = client.post(
        "/webhooks/github",
        data=b"{}",
        headers={"X-Hub-Signature-256": _sign(b"{}"), "Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert CALLS == []


def test_fastapi_valid_signature_runs_the_action() -> None:
    CALLS.clear()
    client = _fastapi_client(_AsyncVerifier())
    body = b'{"repository": {"full_name": "acme/demo"}}'
    response = client.post(
        "/webhooks/github",
        content=body,
        headers={"X-Hub-Signature-256": _sign(body), "Content-Type": "application/json"},
    )
    assert response.status_code == 200
    assert CALLS == [{"repository": {"full_name": "acme/demo"}}]


def test_fastapi_bad_signature_is_401_and_runs_nothing() -> None:
    CALLS.clear()
    client = _fastapi_client(_AsyncVerifier())
    response = client.post(
        "/webhooks/github",
        content=b"{}",
        headers={"X-Hub-Signature-256": "sha256=deadbeef", "Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert response.json()["error"]["code"] == "unauthorized"
    assert CALLS == []


def test_fastapi_without_a_verifier_refuses() -> None:
    CALLS.clear()
    client = _fastapi_client(None)
    response = client.post(
        "/webhooks/github",
        content=b"{}",
        headers={"X-Hub-Signature-256": _sign(b"{}"), "Content-Type": "application/json"},
    )
    assert response.status_code == 401
    assert CALLS == []
