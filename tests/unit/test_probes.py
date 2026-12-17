# tests/unit/test_probes.py
from __future__ import annotations

from rhosocial.agentplane.core.build import build_info
from rhosocial.agentplane.shell.rest.probes import live_payload, ready_payload


def test_build_info_reads_values() -> None:
    info = build_info(
        {
            "AP_BUILD_REVISION": "abcdef123456",
            "AP_BUILD_NUMBER": "42",
            "AP_BUILD_BUILT_AT": "2026-12-12T00:00:00Z",
        }
    )
    assert info.short_revision == "abcdef12"
    assert info.number == "42"
    assert info.as_dict()["built_at"] == "2026-12-12T00:00:00Z"


def test_missing_build_stamp_is_null() -> None:
    info = build_info()
    assert info.revision is None
    assert info.short_revision is None


def test_probe_payloads_are_plain_data() -> None:
    assert live_payload()["status"] == "ok"
    assert "build" in live_payload()
    ready = ready_payload(service="svc")
    assert ready["service"] == "svc"
    assert ready["storage"] == "not_configured"
    assert ready["schema"] is None
    ready = ready_payload(service="svc", schema={"missing_tables": []}, storage={"ping": True})
    assert ready["storage"] == {"ping": True}
    assert ready["schema"] == {"missing_tables": []}
