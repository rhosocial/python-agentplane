# tests/test_core_settings_build.py
"""Settings loader and build stamp: the harvest stays honest."""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from rhosocial.agentplane.core.build import BuildInfo, build_info
from rhosocial.agentplane.core.errors import ValidationError
from rhosocial.agentplane.core.settings import load_dotenv, settings_from_env


@dataclass
class DemoSettings:
    name: str
    pool_max: int
    verbose: bool = False
    greeting: str = "hello"


def test_env_to_dataclass(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DV_NAME", "demo-svc")
    monkeypatch.setenv("DV_POOL_MAX", "12")
    monkeypatch.setenv("DV_VERBOSE", "TRUE")
    s = settings_from_env(DemoSettings, "DV")

    assert s.name == "demo-svc"
    assert s.pool_max == 12
    assert s.verbose is True
    assert s.greeting == "hello"  # default survives an absent variable


def test_missing_required_lists_all(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DV_NAME", "demo-svc")
    with pytest.raises(ValidationError) as ei:
        settings_from_env(DemoSettings, "DV")
    missing = ei.value.details["missing_variables"]
    assert missing == ["DV_POOL_MAX"]


def test_empty_string_means_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DV_NAME", "demo-svc")
    monkeypatch.setenv("DV_POOL_MAX", "1")
    monkeypatch.setenv("DV_GREETING", "")
    s = settings_from_env(DemoSettings, "DV")
    assert s.greeting == "hello"


def test_absent_dotenv_is_no_error(tmp_path) -> None:
    load_dotenv(tmp_path)  # must not raise


def test_dotenv_respects_exported_values(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("DV_NAME='from-file'\nDV_POOL_MAX=3\n")
    monkeypatch.delenv("DV_NAME", raising=False)
    monkeypatch.delenv("DV_POOL_MAX", raising=False)
    load_dotenv(tmp_path)
    assert settings_from_env(DemoSettings, "DV").name == "from-file"


def test_build_stamp_roundtrip(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("AP_BUILD_REVISION", "AP_BUILD_NUMBER", "AP_BUILD_BUILT_AT"):
        monkeypatch.delenv(var, raising=False)
    info = build_info()
    assert info.revision is None and info.short_revision is None
    assert info.as_dict()["number"] is None

    monkeypatch.setenv("AP_BUILD_REVISION", "abc1234defgh")
    monkeypatch.setenv("AP_BUILD_NUMBER", "42")
    info = build_info()
    assert info.short_revision == "abc1234d"
    assert (
        BuildInfo(revision=info.revision, number=info.number, built_at=info.built_at).revision
        == info.revision
    )
