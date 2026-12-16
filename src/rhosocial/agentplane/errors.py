# src/rhosocial/agentplane/errors.py

"""Semantic error vocabulary shared by every track and every shell.

Business code raises these; protocol shells map ``code`` to their own wire
meaning. No HTTP status, MCP error code or CLI exit code belongs here.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class AgentplaneError(Exception):
    """Base of the domain error layer.

    ``code`` is a class-level semantic tag shared across all shells. An
    instance carries a human message, optional machine-readable details and an
    optional retry hint.
    """

    code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
        retry_after: float | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}
        self.retry_after = retry_after

    def __str__(self) -> str:
        return self.message

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
            "details": self.details,
        }
        if self.retry_after is not None:
            payload["retry_after"] = self.retry_after
        return payload


class Unauthenticated(AgentplaneError):
    """No usable identity was presented (REST 401)."""

    code = "unauthorized"


class PermissionDenied(AgentplaneError):
    """Identity known, but a required scope/permission is absent (REST 403)."""

    code = "forbidden"


class ReauthenticationRequired(PermissionDenied):
    """The operation needs a fresh authentication before it can proceed.

    The shell maps this to a redirect instead of a 403 page: the person is sent
    to ``details["redirect_url"]`` and comes back to where they were. A page
    handler that does not redirect still renders it as a permission error.
    """

    code = "reauthentication_required"

    def __init__(self, message: str, *, redirect_url: str = "") -> None:
        super().__init__(message, details={"redirect_url": redirect_url})


class ValidationError(AgentplaneError):
    """The caller's input or declaration is malformed (REST 422)."""

    code = "validation_error"


class NotFound(AgentplaneError):
    """The requested object/action does not exist in this service (REST 404)."""

    code = "not_found"


class DuplicateObject(AgentplaneError):
    """Creating an object that already exists (REST 409)."""

    code = "duplicate_resource"


class StateConflict(AgentplaneError):
    """The request contradicts the object's current state (REST 409)."""

    code = "conflict"


class RateLimited(AgentplaneError):
    """Too many requests in a window; may carry ``retry_after`` (REST 429)."""

    code = "rate_limited"


class ServiceUnavailable(AgentplaneError):
    """The service cannot answer right now (503); retry may help."""

    code = "service_unavailable"


class StorageUnavailable(ServiceUnavailable):
    """The backing store cannot answer right now (503)."""


class PayloadTooLarge(AgentplaneError):
    """The request body exceeded the endpoint's limit (413)."""

    code = "payload_too_large"


class RequestTimeout(AgentplaneError):
    """Reading the request took longer than the endpoint's budget (408)."""

    code = "request_timeout"


class ElicitationUnavailable(AgentplaneError):
    """The host cannot be asked to present something right now.

    Expected, not exceptional: the client may not advertise URL elicitation,
    or the transport may have no back channel to carry the request (a stateless
    single exchange). A shell reports this as "show the URL yourself", and it
    must not leave a stack trace in the log.
    """

    code = "elicitation_unavailable"


class ElicitationInvalidResponse(AgentplaneError):
    """The host answered a URL elicitation with something other than an action.

    ``accept`` / ``decline`` / ``cancel`` are the whole vocabulary; anything
    else (including a missing field) is a peer bug, which the shell reports and
    falls back from. It is never interpreted as consent.
    """

    code = "elicitation_invalid_response"
