# tests/unit/test_probe_storage.py
"""Readiness with a real storage seam: one bounded ping, 503 on failure."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from flask import Flask

from rhosocial.agentplane.application.async_ import AsyncApplication, AsyncMountedAction
from rhosocial.agentplane.application.sync import Application, MountedAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.core.storage.async_ import AsyncStorageModule
from rhosocial.agentplane.core.storage.base import SchemaState, TablePrefix
from rhosocial.agentplane.core.storage.sync import StorageModule
from rhosocial.agentplane.surfaces.async_ import abare_surface
from rhosocial.agentplane.surfaces.sync import bare_surface

from ..scenarios.support import (
    AdminAction,
    AsyncAdminAction,
    AsyncItemAction,
    AsyncReadAction,
    AsyncStrictAction,
    ItemAction,
    ReadAction,
    StrictAction,
    _specs,
)


class _SyncStorage(StorageModule):
    prefix = TablePrefix("t_")

    def __init__(self, ok: bool) -> None:
        self.ok = ok
        self.pings = 0

    def connection(self, timeout: float = 2.0):
        from contextlib import contextmanager

        @contextmanager
        def scope():
            yield None

        return scope()

    def ping(self, timeout_seconds: float = 2.0) -> bool:
        self.pings += 1
        return self.ok

    def schema_state(self) -> SchemaState:
        return SchemaState(missing_tables=("t_items",))


class _AsyncStorage(AsyncStorageModule):
    prefix = TablePrefix("t_")

    def __init__(self, ok: bool) -> None:
        self.ok = ok

    def connection(self, timeout: float = 2.0):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def scope():
            yield None

        return scope()

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        return self.ok

    def schema_state(self) -> SchemaState:
        return SchemaState(missing_tables=("t_items",))


def _sync_app(storage: _SyncStorage) -> Application:
    return Application(
        title="probe-sync",
        settings=None,
        container=Container(storage=storage),
        actions=tuple(
            MountedAction(spec=spec, surface="rest")
            for spec in _specs((ReadAction, AdminAction, StrictAction, ItemAction), "sync")
        ),
        surfaces={"rest": bare_surface("rest")},
    )


def _async_app(storage: _AsyncStorage) -> AsyncApplication:
    return AsyncApplication(
        title="probe-async",
        settings=None,
        container=AsyncContainer(storage=storage),
        actions=tuple(
            AsyncMountedAction(spec=spec, surface="rest")
            for spec in _specs(
                (AsyncReadAction, AsyncAdminAction, AsyncStrictAction, AsyncItemAction), "async"
            )
        ),
        surfaces={"rest": abare_surface("rest")},
    )


def test_flask_readyz_pings_and_reports_schema() -> None:
    storage = _SyncStorage(ok=True)
    app = Flask(__name__)
    _sync_app(storage).mount_rest(app)
    response = app.test_client().get("/readyz")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok"
    assert body["storage"] == {"ping": True}
    assert body["schema"]["missing_tables"] == ["t_items"]
    assert storage.pings == 1


def test_flask_readyz_answers_503_on_failed_ping() -> None:
    app = Flask(__name__)
    _sync_app(_SyncStorage(ok=False)).mount_rest(app)
    response = app.test_client().get("/readyz")
    assert response.status_code == 503
    assert response.get_json()["status"] == "unavailable"


def test_livez_never_touches_storage() -> None:
    storage = _SyncStorage(ok=True)
    app = Flask(__name__)
    _sync_app(storage).mount_rest(app)
    assert app.test_client().get("/livez").status_code == 200
    assert storage.pings == 0


def test_fastapi_readyz_pings_and_reports_schema() -> None:
    app = FastAPI()
    _async_app(_AsyncStorage(ok=True)).mount_rest(app)
    response = TestClient(app).get("/readyz")
    assert response.status_code == 200
    body = response.json()
    assert body["storage"] == {"ping": True}
    assert body["schema"]["missing_tables"] == ["t_items"]


def test_fastapi_readyz_answers_503_on_failed_ping() -> None:
    app = FastAPI()
    _async_app(_AsyncStorage(ok=False)).mount_rest(app)
    assert TestClient(app).get("/readyz").status_code == 503


@pytest.mark.parametrize("path", ["/livez", "/readyz", "/healthz", "/health"])
def test_probe_aliases_are_registered(path: str) -> None:
    app = Flask(__name__)
    _sync_app(_SyncStorage(ok=True)).mount_rest(app)
    assert app.test_client().get(path).status_code == 200
