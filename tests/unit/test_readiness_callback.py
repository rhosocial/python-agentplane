# tests/unit/test_readiness_callback.py
from __future__ import annotations

from collections.abc import Mapping

from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from rhosocial.agentplane.application.async_ import AsyncApplication
from rhosocial.agentplane.application.sync import Application
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.shell.rest.probes import readiness_payload


def test_readiness_payload_keeps_app_vocabulary() -> None:
    ready, body = readiness_payload(
        {"ready": True, "status": "ok", "checks": {"database": "ok"}},
        service="svc",
    )
    assert ready is True
    assert body["checks"] == {"database": "ok"}
    assert body["status"] == "ok"
    assert body["service"] == "svc"
    assert "build" in body

    ready, body = readiness_payload(
        {"ready": False, "status": "not_ready", "checks": {"database": "refused"}},
        service="svc",
    )
    assert ready is False
    assert body["status"] == "not_ready"
    assert body["checks"] == {"database": "refused"}


def test_flask_readiness_callback() -> None:
    application = Application(
        title="probe", settings=None, container=Container(), actions=(), surfaces={}
    )
    app = Flask(__name__)
    application.mount_rest(
        app,
        readiness=lambda: {"ready": False, "status": "not_ready", "checks": {"db": "down"}},
    )
    response = app.test_client().get("/readyz")
    assert response.status_code == 503
    body = response.get_json()
    assert body["checks"] == {"db": "down"}
    assert body["status"] == "not_ready"


def test_fastapi_readiness_callback() -> None:
    application = AsyncApplication(
        title="probe", settings=None, container=AsyncContainer(), actions=(), surfaces={}
    )

    async def readiness() -> Mapping[str, object]:
        return {"ready": True, "checks": {"db": "ok"}}

    app = FastAPI()
    application.mount_rest(app, readiness=readiness)
    response = TestClient(app).get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["checks"] == {"db": "ok"}
    assert body["status"] == "ok"


def test_default_probe_without_callback_still_answers() -> None:
    application = Application(
        title="probe", settings=None, container=Container(), actions=(), surfaces={}
    )
    app = Flask(__name__)
    application.mount_rest(app)
    response = app.test_client().get("/readyz")
    assert response.status_code == 200
    assert response.get_json()["storage"] == "not_configured"
