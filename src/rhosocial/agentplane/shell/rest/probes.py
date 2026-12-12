# src/rhosocial/agentplane/shell/rest/probes.py

"""Probe payloads shared by the Flask and FastAPI REST shells.

``/livez`` proves the process serves and does zero I/O. ``/readyz`` answers
"can this instance answer now"; storage-specific readiness is wired in once the
Container lands. Payloads are pure data and do not import either shell.
"""

from __future__ import annotations

from ...core.build import build_info

HEALTH_PATHS = ("/livez", "/readyz", "/healthz", "/health")


def live_payload() -> dict[str, object]:
    return {"status": "ok", "build": build_info().as_dict()}


def ready_payload(*, service: str = "", storage: str = "not_configured") -> dict[str, object]:
    return {
        "status": "ok",
        "service": service,
        "build": build_info().as_dict(),
        "storage": storage,
    }
