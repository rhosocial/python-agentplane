# tests/scenarios/test_fastapi_rest.py
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from .client import RestClient
from .contract import (
    assert_auth_and_scope,
    assert_input_validation,
    assert_logging,
    assert_path_param,
    assert_probes,
    assert_rate_limit,
    assert_unknown_path,
)
from .support import async_application, sync_application


@pytest.fixture()
def client() -> RestClient:
    app = FastAPI()
    async_application().mount_rest(app)
    return RestClient(TestClient(app))


def test_auth_and_scope(client: RestClient) -> None:
    assert_auth_and_scope(client)


def test_rate_limit(client: RestClient) -> None:
    assert_rate_limit(client)


def test_input_validation(client: RestClient) -> None:
    assert_input_validation(client)


def test_path_param(client: RestClient) -> None:
    assert_path_param(client)


def test_unknown_path(client: RestClient) -> None:
    assert_unknown_path(client)


def test_probes(client: RestClient) -> None:
    assert_probes(client)


def test_logging(caplog, client: RestClient) -> None:
    assert_logging(caplog, client)


def test_fastapi_rejects_sync_application() -> None:
    from rhosocial.agentplane.shell.rest.fastapi import mount

    with pytest.raises(TypeError):
        mount(sync_application(), FastAPI())
