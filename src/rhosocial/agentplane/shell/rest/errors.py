# src/rhosocial/agentplane/shell/rest/errors.py

"""One HTTP mapping table for both REST adapters. Pure data, no framework types."""

from __future__ import annotations

import math
from typing import Any

from ...errors import (
    AgentplaneError,
    DuplicateObject,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    RateLimited,
    RequestTimeout,
    ServiceUnavailable,
    StateConflict,
    Unauthenticated,
    UnsupportedSurface,
    ValidationError,
)

#: Most specific first; ``AgentplaneError`` is the 500 fallback.
ERROR_STATUS: tuple[tuple[type[BaseException], int], ...] = (
    (Unauthenticated, 401),
    (PermissionDenied, 403),
    (ValidationError, 422),
    (NotFound, 404),
    (DuplicateObject, 409),
    (StateConflict, 409),
    (RateLimited, 429),
    (PayloadTooLarge, 413),
    (RequestTimeout, 408),
    (ServiceUnavailable, 503),
    (UnsupportedSurface, 501),
    (AgentplaneError, 500),
)


def status_for(exc: BaseException) -> int:
    for kind, status in ERROR_STATUS:
        if isinstance(exc, kind):
            return status
    return 500


def error_payload(exc: BaseException) -> dict[str, Any]:
    if isinstance(exc, AgentplaneError):
        return {"error": exc.as_dict()}
    return {
        "error": {
            "code": "internal_error",
            "message": "internal server error",
            "details": {},
        }
    }


def headers_for(exc: BaseException) -> dict[str, str]:
    retry_after = getattr(exc, "retry_after", None)
    if retry_after is None:
        return {}
    return {"Retry-After": str(max(1, math.ceil(retry_after)))}
