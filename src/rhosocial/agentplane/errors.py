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


class ConfigurationError(ValidationError):
    """A declaration or a deployment setting is refused at construction.

    Raised while wiring an application, never while serving one: a scope
    vocabulary naming an unknown scope, a token audience that is not https, a
    transport flag combined with something that contradicts it. Finding these
    at the first request means a client is already retrying, so the error
    belongs to startup. It is a :class:`ValidationError` because nothing about
    the *caller* was wrong.
    """

    code = "configuration_error"


class NotFound(AgentplaneError):
    """The requested object/action does not exist in this service (REST 404)."""

    code = "not_found"


class UnsupportedSurface(AgentplaneError):
    """The action exists, but this surface does not carry it (REST 501).

    Distinct from :class:`NotFound` on purpose: the action is part of the
    service and is documented in the surface manifest, so a caller that
    reaches the wrong shell is told "not here", not "no such thing".  Every
    shell answers with this same code instead of skipping the action and
    letting the framework produce a 404 / unknown tool / unknown command.
    """

    code = "unsupported_surface"

    def __init__(self, action: str, surface: str) -> None:
        super().__init__(
            f"action {action!r} is not available on the {surface} surface",
            details={"action": action, "surface": surface},
        )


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


class JwkUnavailable(ServiceUnavailable):
    """No usable signing key, and no way to obtain one.

    Distinct from "this ``kid`` is unknown": an unknown key is a token problem
    and triggers one refresh, while this says the verifier holds no key
    material at all. The first is a client's mistake, the second is this
    deployment's, and collapsing them sends an operator to rotate a credential
    that was never at fault.
    """

    code = "signing_key_unavailable"


class PrincipalNotResolved(AgentplaneError):
    """An identity is verified, but its projection was never resolved.

    Kept apart from :class:`Unauthenticated` for a practical reason: both look
    identical to a client, but only one is about the token. A 401 here would
    send an operator to inspect a credential that is perfectly fine.
    """

    code = "principal_not_resolved"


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
