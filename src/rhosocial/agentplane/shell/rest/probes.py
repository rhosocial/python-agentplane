# src/rhosocial/agentplane/shell/rest/probes.py

"""Probe payloads shared by the Flask and FastAPI REST shells.

``/livez`` proves the process serves and does zero I/O. ``/readyz`` answers
"can this instance answer now" with one bounded ping plus the one-shot schema
state; a failure means "drain", never "restart". Payloads are pure data and do
not import either shell.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...core.build import build_info

HEALTH_PATHS = ("/livez", "/readyz", "/healthz", "/health")


def live_payload() -> dict[str, object]:
    """Liveness: zero I/O by contract. Failure here is the restart trigger."""
    return {"status": "ok", "build": build_info().as_dict()}


def ready_payload(
    *,
    service: str = "",
    schema: dict[str, object] | None = None,
    storage: object = "not_configured",
) -> dict[str, object]:
    """Default readiness body. ``storage`` is the caller's ping verdict or a label."""
    return {
        "status": "ok",
        "service": service,
        "build": build_info().as_dict(),
        "schema": schema,
        "storage": storage,
    }


def readiness_payload(
    report: Mapping[str, Any],
    *,
    service: str = "",
) -> tuple[bool, dict[str, object]]:
    """Turn an application readiness report into ``(ready, body)``.

    The report owns its vocabulary: ``ready`` decides the HTTP status and is
    removed from the body, every other key is kept verbatim (e.g. the tracker's
    ``checks`` and its own ``status``). ``service`` and ``build`` are added only
    when the report does not already provide them.
    """
    ready = bool(report.get("ready", True))
    body: dict[str, object] = {key: value for key, value in report.items() if key != "ready"}
    body.setdefault("status", "ok" if ready else "unavailable")
    body.setdefault("service", service)
    body.setdefault("build", build_info().as_dict())
    return ready, body
