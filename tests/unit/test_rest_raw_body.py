# tests/unit/test_rest_raw_body.py
"""Webhook-shaped REST actions: raw bytes as input, bounded reads, HMAC check."""

from __future__ import annotations

import asyncio
import hashlib
import hmac

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.requests import Request

from rhosocial.agentplane import (
    AccessConfig,
    ActionSpec,
    PayloadTooLarge,
    Principal,
    RequestTimeout,
    RestBinding,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.features.async_.access import AsyncAccessFeature
from rhosocial.agentplane.shell.rest.fastapi import read_bounded_body
from rhosocial.agentplane.surfaces.async_ import AsyncSurface

SECRET = "hook-secret"
SCOPE = "svc.hooks:deliver"
RECEIVED: list[object] = []


def _sign(payload: bytes) -> str:
    return "sha256=" + hmac.new(SECRET.encode(), payload, hashlib.sha256).hexdigest()


class _Verifier:
    async def verify(self, *, payload: bytes, signature: str, headers: dict):
        if not hmac.compare_digest(_sign(payload), signature):
            return None
        return Principal("github", frozenset({SCOPE}))


class _Consume(AsyncAction):
    async def run(self, ctx):
        RECEIVED.append(ctx.input)
        return {"size": len(ctx.input)}


def _app(verifier=None, *, limit: int | None = None) -> FastAPI:
    spec = ActionSpec(
        id="hook.deliver",
        action=_Consume(),
        track="async",
        scopes=frozenset({SCOPE}),
        credential="required",
        surfaces=frozenset({"rest"}),
        rest=RestBinding(path="/hook", method="POST", raw_body=True, body_limit_bytes=limit),
    )
    access = AccessConfig(credential="hmac" if verifier else "none", hmac_verifier=verifier)
    application = AsyncApplication(
        title="hook",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="hook"),),
        surfaces={"hook": AsyncSurface("hook", (AsyncAccessFeature(access),))},
    )
    app = FastAPI()
    application.mount_rest(app)
    return app


def test_raw_body_is_the_action_input() -> None:
    RECEIVED.clear()
    body = b'{"repository": {"full_name": "acme/demo"}}'
    response = TestClient(_app(_Verifier())).post(
        "/hook", content=body, headers={"X-Hub-Signature-256": _sign(body)}
    )
    assert response.status_code == 200
    assert RECEIVED == [body]


def test_signature_covers_the_sent_bytes_not_a_reserialization() -> None:
    RECEIVED.clear()
    body = b'{ "repository" :  {"full_name":"acme/demo"} }'
    client = TestClient(_app(_Verifier()))
    assert (
        client.post("/hook", content=body, headers={"X-Hub-Signature-256": _sign(body)}).status_code
        == 200
    )
    assert (
        client.post(
            "/hook", content=b"{}", headers={"X-Hub-Signature-256": _sign(body)}
        ).status_code
        == 401
    )
    assert RECEIVED == [body]


def test_oversized_body_is_413_and_runs_nothing() -> None:
    RECEIVED.clear()
    body = b"x" * 32
    response = TestClient(_app(_Verifier(), limit=16)).post(
        "/hook", content=body, headers={"X-Hub-Signature-256": _sign(body)}
    )
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "payload_too_large"
    assert RECEIVED == []


def _request(delay: float = 0.0, chunk: bytes = b"x") -> Request:
    scope = {"type": "http", "method": "POST", "path": "/", "headers": [], "query_string": b""}

    async def receive():
        await asyncio.sleep(delay)
        return {"type": "http.request", "body": chunk, "more_body": False}

    return Request(scope, receive)


async def test_read_bounded_body_times_out() -> None:
    with pytest.raises(RequestTimeout):
        await read_bounded_body(_request(delay=0.05), timeout=0.01)


async def test_read_bounded_body_rejects_oversize_streams() -> None:
    with pytest.raises(PayloadTooLarge):
        await read_bounded_body(_request(chunk=b"x" * 10), limit=4)


async def test_read_bounded_body_without_limits_reads_fully() -> None:
    assert await read_bounded_body(_request(chunk=b"abc")) == b"abc"


def test_no_content_status_has_no_body() -> None:
    spec = ActionSpec(
        id="hook.delete",
        action=_Consume(),
        track="async",
        credential="none",
        surfaces=frozenset({"rest"}),
        rest=RestBinding(path="/hook", method="DELETE", status=204),
    )
    application = AsyncApplication(
        title="hook",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="hook"),),
        surfaces={"hook": AsyncSurface("hook", ())},
    )
    app = FastAPI()
    application.mount_rest(app)
    response = TestClient(app).delete("/hook")
    assert response.status_code == 204
    assert response.content == b""
