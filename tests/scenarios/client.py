# tests/scenarios/client.py
from __future__ import annotations

from typing import Any

from fastapi.testclient import TestClient as _FastAPIClient
from flask.testing import FlaskClient as _FlaskClient


class Response:
    def __init__(self, raw: Any) -> None:
        self._raw = raw

    @property
    def status_code(self) -> int:
        return int(self._raw.status_code)

    @property
    def headers(self) -> Any:
        return self._raw.headers

    def json(self) -> Any:
        if hasattr(self._raw, "get_json"):
            return self._raw.get_json()
        return self._raw.json()


class RestClient:
    """Uniform facade over Flask's test client and FastAPI's TestClient."""

    def __init__(self, raw: _FlaskClient | _FastAPIClient) -> None:
        self._raw = raw

    def get(self, path: str, *, headers: dict[str, str] | None = None) -> Response:
        return Response(self._raw.get(path, headers=headers))

    def post(
        self,
        path: str,
        *,
        json: Any = None,
        headers: dict[str, str] | None = None,
    ) -> Response:
        return Response(self._raw.post(path, json=json, headers=headers))
