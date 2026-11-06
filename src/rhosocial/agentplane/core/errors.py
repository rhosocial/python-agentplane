# src/rhosocial/agentplane/core/errors.py

"""The domain error layer, transplanted from the tracker's verified cross-section.

Tracker discipline: the core speaks in *semantic* errors (``not_found``,
``forbidden``, ...); a protocol shell renders them. That is why no status
code lives here -- the HTTP mapping is ``shell.rest.errors``. The codes are
the protocol-independent vocabulary; every shell maps the same code to its
own wire meaning (v0 frozen-surface).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class AgentplaneError(Exception):
    """Base of the domain error layer.

    ``code`` is a class-level semantic tag shared across all shells. An
    instance carries a human message and optional machine-readable details.
    Subclasses exist for every condition a shell must render distinctly.
    """

    code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, Any] = dict(details) if details else {}

    def __str__(self) -> str:
        return self.message


class Unauthenticated(AgentplaneError):
    """No usable identity was presented (renders as 401)."""

    code = "unauthorized"


class PermissionDenied(AgentplaneError):
    """Identity known, but the required scope/permission is absent (403)."""

    code = "forbidden"


class ValidationError(AgentplaneError):
    """The caller's input is malformed or impossible (400)."""

    code = "validation_error"


class NotFound(AgentplaneError):
    """The requested object does not exist in this service's view (404)."""

    code = "not_found"


class DuplicateObject(AgentplaneError):
    """Creating an object that already exists (409, duplicate_resource)."""

    code = "duplicate_resource"


class StateConflict(AgentplaneError):
    """The request contradicts the object's current state (409, conflict)."""

    code = "conflict"


class RateLimited(AgentplaneError):
    """The caller issued too many requests in a window (429)."""

    code = "rate_limited"


class StorageUnavailable(AgentplaneError):
    """The backing store cannot answer right now (503); retry may help."""

    code = "service_unavailable"
