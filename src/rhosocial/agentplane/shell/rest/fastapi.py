# src/rhosocial/agentplane/shell/rest/fastapi.py

"""FastAPI REST shell (async track).

Never imports ``shell/rest/flask.py`` and never calls a sync Application.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.requests import ClientDisconnect

from ...application.async_ import AsyncApplication
from ...errors import (
    AgentplaneError,
    PayloadTooLarge,
    RequestTimeout,
    UnsupportedSurface,
    ValidationError,
)
from ...surfaces.contract import surface_token
from ...surfaces.projection import rest_openapi_extra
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
    """Register every ActionSpec with a rest binding as a FastAPI route.

    An action that is reachable on another surface but has no REST binding is
    registered as an explicit unsupported stub instead of being skipped, so
    the route answers ``unsupported_surface`` (501) rather than 404.
    """
    if not inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("FastAPI shell requires an AsyncApplication, got a sync dispatch")

    manifest = application.surface_manifest()
    seen: dict[tuple[str, str], str] = {}
    for mounted in application.actions:
        spec = mounted.spec
        contract = manifest.action(spec.id)
        if contract is None:
            continue
        binding = contract.binding("rest")
        if binding is None:
            continue
        if binding.stub:
            for method in binding.methods:
                _reserve(seen, binding.path, method, spec.id)
                app.add_api_route(
                    binding.path,
                    _make_unsupported_endpoint(spec),
                    methods=[method],
                    name=(
                        f"agentplane_unsupported_rest_{surface_token(spec.id)}_" f"{method.lower()}"
                    ),
                    operation_id=(
                        f"agentplane_unsupported_rest_{surface_token(spec.id)}_" f"{method.lower()}"
                    ),
                    status_code=501,
                    openapi_extra=rest_openapi_extra(spec, unsupported=True),
                )
            continue
        rest = spec.rest
        if rest is None:  # pragma: no cover - the manifest is built from the spec
            raise ValidationError(f"action {spec.id!r} has no rest binding")
        _reserve(seen, rest.path, rest.method, spec.id)
        app.add_api_route(
            rest.path,
            _make_endpoint(application, spec),
            methods=[rest.method],
            name=f"agentplane_{spec.id}",
            status_code=rest.status,
            openapi_extra=rest_openapi_extra(spec),
        )
    if probes:
        mount_probes(app, application.title, container=application.container, readiness=readiness)


def _reserve(
    seen: dict[tuple[str, str], str],
    path: str,
    method: str,
    action_id: str,
) -> None:
    key = (path, method)
    if key in seen:
        raise ValidationError(
            f"duplicate REST route {method} {path}",
            details={"actions": [seen[key], action_id]},
        )
    seen[key] = action_id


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
    async def endpoint(request: Request) -> Response:
        try:
            raw, body = await _raw_input(request, spec)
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
        except ClientDisconnect:
            # The sender gave up mid-body; the next delivery (or a read) repairs
            # the gap, so this is an answer, not a traceback.
            return JSONResponse({"status": "disconnected"})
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
        if spec.rest.status == 204:
            return Response(status_code=204)
        return JSONResponse(status_code=spec.rest.status, content=to_payload(result))

    return endpoint


def _make_unsupported_endpoint(spec: Any) -> Any:
    """The REST stub: an explicit "this surface does not carry the action"."""

    async def endpoint() -> Response:
        exc = UnsupportedSurface(spec.id, "rest")
        return JSONResponse(
            status_code=status_for(exc),
            content=error_payload(exc),
            headers=headers_for(exc),
        )

    return endpoint


async def read_bounded_body(
    request: Request,
    *,
    limit: int | None = None,
    timeout: float | None = None,
) -> bytes:
    """Read the whole body, refusing one that is too big or too slow.

    A webhook body is attacker-controlled: it may be enormous and may arrive
    one byte at a time. Without a bound, one caller can exhaust the process.
    With no limit and no timeout this is exactly ``request.body()``.
    """
    if limit is None and timeout is None:
        return await request.body()

    chunks: list[bytes] = []
    size = 0

    async def pump() -> None:
        nonlocal size
        async for chunk in request.stream():
            if not chunk:
                continue
            size += len(chunk)
            if limit is not None and size > limit:
                raise PayloadTooLarge(
                    f"request body exceeds {limit} bytes",
                    details={"limit": limit},
                )
            chunks.append(chunk)

    try:
        await asyncio.wait_for(pump(), timeout if timeout and timeout > 0 else None)
    except asyncio.TimeoutError as exc:
        raise RequestTimeout(
            "reading the request body timed out",
            details={"timeout_seconds": timeout},
        ) from exc
    return b"".join(chunks)


async def _raw_input(request: Request, spec: Any) -> tuple[dict[str, Any], bytes]:
    rest = spec.rest
    body = await read_bounded_body(
        request,
        limit=rest.body_limit_bytes if rest is not None else None,
        timeout=rest.body_timeout_seconds if rest is not None else None,
    )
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
