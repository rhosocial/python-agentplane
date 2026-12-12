# src/rhosocial/agentplane/shell/rest/fastapi.py

"""FastAPI REST shell (async track).

Never imports ``shell/rest/flask.py`` and never calls a sync Application.
"""

from __future__ import annotations

import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ...application.async_ import AsyncApplication
from ...errors import AgentplaneError, ValidationError
from .context import build_context
from .errors import error_payload, headers_for, status_for
from .probes import HEALTH_PATHS, live_payload, readiness_payload, ready_payload
from .render import to_payload

logger = logging.getLogger("rhosocial.agentplane.rest.fastapi")

_PING_BUDGET_SECONDS = 2.0


def mount(
    application: AsyncApplication,
    app: FastAPI,
    *,
    probes: bool = True,
    readiness: Callable[[], Awaitable[Mapping[str, Any]]] | None = None,
) -> None:
    """Register every ActionSpec with a rest binding as a FastAPI route."""
    if not inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("FastAPI shell requires an AsyncApplication, got a sync dispatch")

    seen: dict[tuple[str, str], str] = {}
    for mounted in application.actions:
        spec = mounted.spec
        if "rest" not in spec.surfaces or spec.rest is None:
            continue
        key = (spec.rest.path, spec.rest.method)
        if key in seen:
            raise ValidationError(
                f"duplicate REST route {spec.rest.method} {spec.rest.path}",
                details={"actions": [seen[key], spec.id]},
            )
        seen[key] = spec.id
        app.add_api_route(
            spec.rest.path,
            _make_endpoint(application, spec),
            methods=[spec.rest.method],
            name=f"agentplane_{spec.id}",
            status_code=spec.rest.status,
        )
    if probes:
        mount_probes(app, application.title, container=application.container, readiness=readiness)


def mount_probes(
    app: FastAPI,
    title: str,
    *,
    container: Any = None,
    readiness: Callable[[], Awaitable[Mapping[str, Any]]] | None = None,
) -> None:
    """Register ``/livez`` (zero I/O) and readiness aliases once.

    ``readiness`` is the application's own async report. When given it owns the
    body; the framework only derives the HTTP status.
    """
    if any(getattr(route, "path", None) == "/livez" for route in app.routes):
        return

    storage = container.real_storage() if container is not None else None
    schema = container.schema_state().as_dict() if container is not None else None

    async def live() -> JSONResponse:
        return JSONResponse(live_payload())

    async def ready() -> JSONResponse:
        if readiness is not None:
            ready_now, body = readiness_payload(await readiness(), service=title)
            return JSONResponse(body, status_code=200 if ready_now else 503)
        if storage is None:
            return JSONResponse(ready_payload(service=title, schema=schema))
        try:
            ok = await storage.ping(timeout_seconds=_PING_BUDGET_SECONDS)
        except Exception:  # noqa: BLE001 - a probe must answer, never raise
            logger.exception("readiness probe raised")
            ok = False
        state = ready_payload(service=title, schema=schema, storage={"ping": ok})
        state["status"] = "ok" if ok else "unavailable"
        return JSONResponse(state, status_code=200 if ok else 503)

    app.add_api_route(
        "/livez", live, methods=["GET"], include_in_schema=False, name="agentplane_probe_livez"
    )
    for path in HEALTH_PATHS[1:]:
        app.add_api_route(
            path,
            ready,
            methods=["GET"],
            include_in_schema=False,
            name="agentplane_probe_" + path.strip("/").replace("/", "_"),
        )


def _make_endpoint(application: AsyncApplication, spec: Any) -> Any:
    async def endpoint(request: Request) -> JSONResponse:
        try:
            raw, body = await _raw_input(request)
            ctx = build_context(
                spec,
                credential=_bearer(request),
                raw=raw,
                method=request.method,
                path=request.url.path,
                client_key=request.client.host if request.client else "anonymous",
                trace_id=request.headers.get("x-request-id", ""),
                raw_body=body,
                headers=dict(request.headers),
            )
        except AgentplaneError as exc:
            return JSONResponse(
                status_code=status_for(exc),
                content=error_payload(exc),
                headers=headers_for(exc),
            )
        try:
            result = await application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            return JSONResponse(
                status_code=status_for(exc),
                content=error_payload(exc),
                headers=headers_for(exc),
            )
        except Exception:  # noqa: BLE001 - shell maps unknown failures
            logger.exception("unhandled action failure: %s", spec.id)
            return JSONResponse(
                status_code=500,
                content=error_payload(RuntimeError("internal")),
            )
        return JSONResponse(status_code=spec.rest.status, content=to_payload(result))

    return endpoint


async def _raw_input(request: Request) -> tuple[dict[str, Any], bytes]:
    body = await request.body()
    raw: dict[str, Any] = {}
    if request.headers.get("content-type", "").split(";")[0].strip() == "application/json":
        try:
            parsed = json.loads(body) if body else None
        except ValueError as exc:
            raise ValidationError("invalid JSON body") from exc
        if isinstance(parsed, dict):
            raw.update(parsed)
    raw.update(request.query_params)
    raw.update(request.path_params)
    return raw, body


def _bearer(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    return header[7:].strip() or None
