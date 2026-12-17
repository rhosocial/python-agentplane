# tests/unit/test_settings.py
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.core.settings import SettingsProvider, settings_from_mapping
from rhosocial.agentplane.deploy.settings import load_dotenv, settings_from_env


@dataclass
class _Settings:
    host: str = "localhost"
    port: int = 8000
    debug: bool = False
    token: str | None = None


def test_settings_from_env(monkeypatch) -> None:
    monkeypatch.setenv("APP_HOST", "0.0.0.0")
    monkeypatch.setenv("APP_PORT", "9000")
    monkeypatch.setenv("APP_DEBUG", "true")
    monkeypatch.setenv("APP_TOKEN", "secret")
    settings = settings_from_env(_Settings, "APP")
    assert settings.host == "0.0.0.0"
    assert settings.port == 9000
    assert settings.debug is True
    assert settings.token == "secret"


class _MappingProvider(SettingsProvider):
    """The smallest provider: a fixed mapping."""

    def __init__(self, values: dict) -> None:
        self._values = values

    def values(self) -> dict:
        return self._values


def test_settings_from_mapping_is_pure_and_typed() -> None:
    settings = settings_from_mapping(
        _Settings, _MappingProvider({"port": 9000, "debug": True}).values()
    )
    assert settings.port == 9000
    assert settings.debug is True
    assert settings.host == "localhost"


def test_defaults_are_kept(monkeypatch) -> None:
    for name in ("APP_HOST", "APP_PORT", "APP_DEBUG", "APP_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    settings = settings_from_env(_Settings, "APP")
    assert settings.host == "localhost"
    assert settings.port == 8000
    assert settings.token is None


def test_required_secret_is_enforced(monkeypatch) -> None:
    monkeypatch.delenv("APP_TOKEN", raising=False)
    with pytest.raises(ValidationError):
        settings_from_env(_Settings, "APP", require={"token"})


def test_load_dotenv_does_not_override(tmp_path: Path) -> None:
    key = "AP_DOTENV_TEST"
    os.environ.pop(key, None)
    (tmp_path / ".env").write_text(f"{key}=from-file\n", encoding="utf-8")
    try:
        load_dotenv(tmp_path)
        assert os.environ[key] == "from-file"
    finally:
        os.environ.pop(key, None)
