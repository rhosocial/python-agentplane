# src/rhosocial/agentplane/shell/rest/errors.py

"""Wire errors: the domain layer rendered for HTTP.

Tracker discipline holds: one envelope shared by every handler, one place
per status mapping, and an unknown exception answers ``internal_error``
without leaking its text (v0 frozen-surface).
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from ...core.errors import AgentplaneError

logger = logging.getLogger("agentplane.rest")

#: Semantic code -> HTTP status. The only HTTP knowledge in this mapping;
#: the core never reads it.
STATUS_FOR_CODE: dict[str, int] = {
    "unauthorized": 401,
    "forbidden": 403,
    "validation_error": 400,
    "not_found": 404,
    "duplicate_resource": 409,
    "conflict": 409,
    "rate_limited": 429,
    "service_unavailable": 503,
    "invalid_link": 400,
    "link_expired": 410,
    "internal_error": 500,
}


class APIError(Exception):
    """A domain error on its way to the wire, already HTTP-decided."""

    def __init__(
        self, code: str, message: str, *, details: dict[str, Any], status_code: int
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.details = details
        self.status_code = status_code


def _status_for(code: str) -> int:
    return STATUS_FOR_CODE.get(code, 500)


def from_domain(exc: AgentplaneError) -> APIError:
    """Translate the core vocabulary into a decided HTTP answer."""
    return APIError(
        code=exc.code,
        message=exc.message,
        details=dict(exc.details),
        status_code=_status_for(exc.code),
    )


def error_response(exc: APIError) -> JSONResponse:
    """Render one error in the envelope shared by all handlers."""
    return JSONResponse(
        status_code=exc.status_code,
        content={"error": {"code": exc.code, "message": exc.message, "details": exc.details}},
    )


Handler = Callable[[Request, Exception], Awaitable[JSONResponse]]


async def _handle_domain(request: Request, exc: AgentplaneError) -> JSONResponse:
    return error_response(from_domain(exc))


async def _handle_api_error(request: Request, exc: APIError) -> JSONResponse:
    return error_response(exc)


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    """Unknown exceptions answer plain internal_error, never their text."""
    logger.exception("unhandled error on %s %s", request.method, request.url.path)
    return error_response(
        APIError(code="internal_error", message="internal error", details={}, status_code=500)
    )


def register_error_handlers(app: FastAPI) -> None:
    from typing import cast

    app.add_exception_handler(AgentplaneError, cast(Any, _handle_domain))
    app.add_exception_handler(APIError, cast(Any, _handle_api_error))
    app.add_exception_handler(Exception, cast(Any, _handle_unexpected))
