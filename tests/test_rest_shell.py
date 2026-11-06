# tests/test_rest_shell.py
"""REST shell against the demo double: probes, identity, scope, envelope."""

from __future__ import annotations

import pytest
from starlette.testclient import TestClient

from rhosocial.agentplane.shell.rest.app import create_app, route_inventory
from tests.demo_app import DEMO_TOKEN, DemoContainer, DemoSettings


def _client(api_key: str = DEMO_TOKEN) -> TestClient:
    return TestClient(create_app(DemoContainer(DemoSettings(api_key=api_key))))


def test_livez_zero_io_and_build_block() -> None:
    with _client() as client:
        res = client.get("/livez")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert set(body["build"]) == {"revision", "short_revision", "number", "built_at"}
    assert body["build"]["revision"] is None  # unstamped answers null


@pytest.mark.parametrize("path", ["/readyz", "/healthz", "/health"])
def test_readyz_and_aliases(path: str) -> None:
    with _client() as client:
        res = client.get(path)
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["storage"] == "not_applicable"  # NullStorage answers honestly


def test_scoped_route_requires_credential() -> None:
    with _client() as client:
        assert client.get("/hi").status_code == 401
        assert client.get("/hi", headers={"Authorization": "Bearer wrong"}).status_code == 401
        ok = client.get("/hi", headers={"Authorization": f"Bearer {DEMO_TOKEN}"})
    assert ok.status_code == 200
    assert ok.json() == {"message": "hello"}


def test_missing_scope_is_forbidden_envelope() -> None:
    with _client() as client:
        res = client.get("/admin/hint", headers={"Authorization": f"Bearer {DEMO_TOKEN}"})
    assert res.status_code == 403
    err = res.json()["error"]
    assert err["code"] == "forbidden"
    assert err["details"]["scope"] == "demo.admin:write"


def test_error_envelope_shape_on_unexpected() -> None:
    with TestClient(
        create_app(DemoContainer(DemoSettings(api_key=DEMO_TOKEN))),
        raise_server_exceptions=False,
    ) as client:
        boom = client.get("/boom", headers={"Authorization": f"Bearer {DEMO_TOKEN}"})
        unscoped_boom = client.get("/boom")
    assert boom.status_code == 500
    assert boom.json()["error"]["code"] == "internal_error"
    assert unscoped_boom.status_code == 401


def test_dev_mode_serves_everything() -> None:
    with _client(api_key="") as client:
        assert client.get("/hi").status_code == 200


def test_route_inventory_names_the_shell_surface() -> None:
    app = create_app(DemoContainer(DemoSettings(api_key=DEMO_TOKEN)))
    rows = route_inventory(app)
    paths = {r["path"] for r in rows}
    assert {"/hi", "/admin/hint", "/boom"}.issubset(paths)
