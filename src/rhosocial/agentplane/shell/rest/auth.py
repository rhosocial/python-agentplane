# src/rhosocial/agentplane/shell/rest/auth.py

"""REST middleware: identity resolution and per-request storage scope.

Harvested as one solid pair from the tracker: identity runs before and
outside the storage scope (an unauthenticated request never acquires a
connection), and the probe paths are exempt from both (v0 frozen-surface).
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.types import ASGIApp

from ...core.errors import AgentplaneError
from ...modules.storage import StorageModule
from ...security.identity import IdentityProvider
from .errors import error_response, from_domain


class IdentityMiddleware(BaseHTTPMiddleware):
    """Resolve ``Authorization: Bearer <token>`` into an AccessContext.

    The context is parked on ``request.state.access_context``; scope
    guards read only that. Exempt paths pass untouched (probes; whatever
    else the deployment declares, e.g. webhook receivers).
    """

    def __init__(
        self,
        app: ASGIApp,
        provider: IdentityProvider,
        *,
        exempt: Sequence[str] = (),
    ) -> None:
        super().__init__(app)
        self._provider = provider
        self._exempt = frozenset(exempt)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path in self._exempt:
            return await call_next(request)
        header = request.headers.get("authorization", "")
        token = header.removeprefix("Bearer ").strip() or None
        try:
            context = await self._provider.resolve(token)
        except AgentplaneError as exc:
            return error_response(from_domain(exc))
        request.state.access_context = context
        return await call_next(request)


class StorageScopeMiddleware(BaseHTTPMiddleware):
    """One storage connection scope per handled request.

    Every request occupies one slot of the app-declared pool for its whole
    handling -- long waits included; that is the tracker deployment's
    sizing discipline (``pool_max >= concurrent long polls + ordinary
    requests``). Probe paths are exempt so liveness cannot be starved by a
    saturated pool.
    """

    def __init__(
        self,
        app: ASGIApp,
        storage: StorageModule,
        *,
        exempt: Sequence[str] = (),
    ) -> None:
        super().__init__(app)
        self._storage = storage
        self._exempt = frozenset(exempt)

    async def dispatch(
        self, request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        if request.url.path in self._exempt:
            return await call_next(request)
        async with self._storage.connection():
            return await call_next(request)
