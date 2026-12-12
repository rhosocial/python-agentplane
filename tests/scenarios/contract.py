# tests/scenarios/contract.py
"""The same REST contract assertions run against Flask and FastAPI."""

from __future__ import annotations

import logging

from .client import RestClient

ALICE = {"Authorization": "Bearer alice-read"}
BOB = {"Authorization": "Bearer bob-admin"}


def assert_auth_and_scope(client: RestClient) -> None:
    ok = client.post("/data/read", json={"v": 1}, headers=ALICE)
    assert ok.status_code == 200
    assert ok.json()["subject"] == "alice"

    admin = client.post("/data/admin", json={}, headers=BOB)
    assert admin.status_code == 200
    assert admin.json()["ok"] is True

    denied = client.post("/data/admin", json={}, headers=ALICE)
    assert denied.status_code == 403
    assert denied.json()["error"]["code"] == "forbidden"

    missing = client.post("/data/read", json={})
    assert missing.status_code == 401
    assert missing.json()["error"]["code"] == "unauthorized"

    invalid = client.post("/data/read", json={}, headers={"Authorization": "Bearer nope"})
    assert invalid.status_code == 401
    assert invalid.json()["error"]["code"] == "unauthorized"


def assert_rate_limit(client: RestClient) -> None:
    codes = [client.post("/data/read", json={}, headers=ALICE).status_code for _ in range(3)]
    assert codes == [200, 200, 429]

    limited = client.post("/data/read", json={}, headers=ALICE)
    assert limited.status_code == 429
    assert limited.json()["error"]["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) >= 1

    # A different subject has its own bucket.
    assert client.post("/data/read", json={}, headers=BOB).status_code == 200


def assert_input_validation(client: RestClient) -> None:
    missing = client.post("/data/strict", json={}, headers=ALICE)
    assert missing.status_code == 422
    assert missing.json()["error"]["code"] == "validation_error"

    ok = client.post("/data/strict", json={"v": "x"}, headers=ALICE)
    assert ok.status_code == 200
    assert ok.json()["v"] == "x"


def assert_path_param(client: RestClient) -> None:
    response = client.get("/data/items/42", headers=ALICE)
    assert response.status_code == 200
    assert response.json()["item_id"] == "42"


def assert_unknown_path(client: RestClient) -> None:
    assert client.get("/nope").status_code == 404


def assert_probes(client: RestClient) -> None:
    live = client.get("/livez")
    assert live.status_code == 200
    assert live.json()["status"] == "ok"
    assert "build" in live.json()

    ready = client.get("/readyz")
    assert ready.status_code == 200
    assert ready.json()["status"] == "ok"
    assert ready.json()["service"]

    assert client.get("/health").status_code == 200


def assert_logging(caplog, client: RestClient) -> None:
    caplog.set_level(logging.INFO, logger="rhosocial.agentplane")

    client.post("/data/read", json={"v": 1}, headers=ALICE)
    record = next(r for r in caplog.records if r.name == "rhosocial.agentplane")
    assert record.action == "read"
    assert record.subject == "alice"
    assert record.code == "ok"
    assert record.ok is True
    assert record.trace_id
    assert "alice-read" not in str(record.__dict__)

    caplog.clear()
    client.post("/data/read", json={})
    record = next(r for r in caplog.records if r.name == "rhosocial.agentplane")
    assert record.code == "unauthorized"
    assert record.ok is False
