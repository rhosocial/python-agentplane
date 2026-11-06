# src/rhosocial/agentplane/shell/rest/app.py

"""REST shell factory: one call assembles what the tracker verified.

Transplanted shapes, unchanged in spirit:

* probes split -- ``/livez`` proves the process serves and does *zero I/O*
  (only restarting fails it); ``/readyz`` proves this instance can answer
  now (one probe ping, tight budget; failure drains, never restarts) and
  carries the build block plus the one-shot schema state. ``/health`` /
  ``/healthz`` alias ``/readyz``.
* build stamp core comes from :mod:`...core.build`; ``None`` fields are
  shown as null, never fabricated.
* the application registers its routes on the returned app with FastAPI
  decorators in place（裁定 1）; :func:`route_inventory` renders the
  auto-generated, grep-able list so "what URLs does this service answer"
  stays a textual fact (v0 frozen-surface).
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from typing import TYPE_CHECKING, Any, cast

from fastapi import FastAPI

from ...core.build import build_info
from ...core.container import AppContainer, storage_or_none
from .auth import IdentityMiddleware, StorageScopeMiddleware
from .errors import register_error_handlers

if TYPE_CHECKING:
    from ...modules.storage import StorageModule

logger = logging.getLogger("agentplane.rest")

#: Paths exempt from identity and from the per-request storage scope.
HEALTH_PATHS = ("/livez", "/readyz", "/healthz", "/health")

_PING_BUDGET_SECONDS = 2.0


def create_app(
    container: AppContainer,
    *,
    title: str | None = None,
    version: str | None = None,
    exempt: Sequence[str] = HEALTH_PATHS,
) -> FastAPI:
    """Assemble the REST shell for a built container.

    Routes land via ``container.configure_rest(app)`` -- FastAPI decorators
    in place. Identity (when declared) and the storage scope are added as
    middleware; the probe paths are exempt by default.
    """
    from ... import __version__

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        storage = storage_or_none(container)
        if storage is not None:
            async with storage.connection():
                app.state.schema_state = storage.schema_state().as_dict()
                await container.start()
        else:
            app.state.schema_state = None
            await container.start()
        logger.info("%s started; serving", container.title)
        try:
            yield
        finally:
            await container.stop()
            logger.info("%s stopped", container.title)

    app = FastAPI(
        title=title or container.title,
        version=version or __version__,
        lifespan=lifespan,
    )
    register_error_handlers(app)

    identity = container.identity
    if identity is None:
        logger.warning(
            "%s serves REST with no identity provider: every caller is "
            "anonymous by construction. Only acceptable for fully private "
            "networks; declare FixedTokenIdentity otherwise.",
            container.title,
        )
    elif getattr(identity, "dev_mode", False):
        logger.warning(
            "%s starts with an empty REST credential: running in "
            "local-development identity mode (every caller is the dev "
            "operator). Do not expose this deployment.",
            container.title,
        )
    if identity is not None:
        app.add_middleware(IdentityMiddleware, provider=identity, exempt=exempt)
    storage = storage_or_none(container)
    if storage is not None:
        app.add_middleware(StorageScopeMiddleware, storage=storage, exempt=exempt)

    _register_probes(app, container, storage)
    container.configure_rest(app)
    return app


def _register_probes(
    app: FastAPI,
    container: AppContainer,
    storage: StorageModule | None,
) -> None:
    from fastapi.responses import JSONResponse

    @app.get("/livez", include_in_schema=False)
    async def livez() -> JSONResponse:
        # Zero I/O by contract: failure here is the restart trigger.
        return JSONResponse({"status": "ok", "build": build_info().as_dict()})

    async def _readyz() -> JSONResponse:
        state: dict[str, object] = {
            "service": container.title,
            "build": build_info().as_dict(),
            "schema": app.state.schema_state,
        }
        if storage is None:
            state["status"] = "ok"
            state["storage"] = "not_applicable"
            return JSONResponse(state)
        try:
            ok = await _ping(storage)
        except Exception:
            logger.exception("readiness probe raised")
            ok = False
        state["status"] = "ok" if ok else "unavailable"
        state["storage"] = {"ping": ok}
        return JSONResponse(state, status_code=200 if ok else 503)

    @app.get("/readyz", include_in_schema=False)  # and aliases below
    async def readyz_path() -> JSONResponse:
        return await _readyz()

    @app.get("/healthz", include_in_schema=False)
    async def healthz_path() -> JSONResponse:
        return await _readyz()

    @app.get("/health", include_in_schema=False)
    async def health_path() -> JSONResponse:
        return await _readyz()


async def _ping(storage: StorageModule) -> bool:
    return await storage.ping(timeout_seconds=_PING_BUDGET_SECONDS)


def route_inventory(app: FastAPI) -> list[dict[str, object]]:
    """Grep-able list of routes the shell answers (裁定 1's export).

    Rendered from the registered APIRoutes: ``path`` plus its methods and
    handler name. Deliberately textual/deterministic so a route list can be
    diffed in review and grepped in operations.
    """
    rows: list[dict[str, object]] = []
    for base_route in app.routes:
        route = cast(Any, base_route)
        methods = getattr(route, "methods", None)
        if methods is None:
            continue  # mounted sub-apps / resources, not hand-written routes
        rows.append(
            {
                "path": route.path,
                "methods": ",".join(sorted(m for m in methods if m != "HEAD")),
                "name": route.name,
            }
        )
    return rows
