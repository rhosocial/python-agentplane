# src/rhosocial/agentplane/errors.py

"""Semantic error vocabulary shared by every track and every shell.

Business code raises these; protocol shells map ``code`` to their own wire
meaning. No HTTP status, MCP error code or CLI exit code belongs here.

What *does* belong here is the **family** a refusal falls into — the one
classification REST, MCP, Web and CLI all place it by (see
:class:`ErrorFamily`), and the **refusal payload** they project it onto (see
:class:`Refusal`). Each shell still decides how its protocol spells a family
(an HTTP status, an ``isError`` tool result, an exit code); none of them decides
*which* family an error is.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class ErrorFamily(str, Enum):
    """The category a refusal belongs to, shared by every shell.

    One error can be spelled many ways on the wire — ``422`` for REST,
    ``isError`` plus a structured payload for MCP, an exit code for a CLI — but
    an application must not have to teach each shell which *kind* of failure its
    own error code is. The family is that answer, derived from the error class
    (the same ``isinstance`` walk REST already performs), never from the code
    string: a code an application invents lands in the family its class
    declares, without the framework having heard of it.

    ``UNAUTHENTICATED`` and ``UNAUTHORIZED`` are kept apart on purpose: the
    first says no usable identity was presented (retrying with a credential
    helps), the second says the identity is known and not allowed (a credential
    will not help). They may share a wire number where the protocol has one slot
    for both, but a log that cannot tell them apart sends an operator to inspect
    the wrong thing.
    """

    VALIDATION = "validation"
    UNAUTHENTICATED = "unauthenticated"
    UNAUTHORIZED = "unauthorized"
    NOT_FOUND = "not_found"
    CONFLICT = "conflict"
    UNAVAILABLE = "unavailable"
    INTERNAL = "internal"

    @classmethod
    def table(cls) -> tuple[tuple[type[BaseException], ErrorFamily], ...]:
        """Most specific first; the last entry is the fallback every error hits."""
        return (
            (Unauthenticated, cls.UNAUTHENTICATED),
            (PermissionDenied, cls.UNAUTHORIZED),
            (ValidationError, cls.VALIDATION),
            (PayloadTooLarge, cls.VALIDATION),
            (NotFound, cls.NOT_FOUND),
            (DuplicateObject, cls.CONFLICT),
            (StateConflict, cls.CONFLICT),
            (RateLimited, cls.UNAVAILABLE),
            (RequestTimeout, cls.UNAVAILABLE),
            (ServiceUnavailable, cls.UNAVAILABLE),
            (AgentplaneError, cls.INTERNAL),
        )

    @classmethod
    def of(cls, exc: BaseException) -> ErrorFamily:
        """The family *exc* falls into; ``INTERNAL`` for anything unclassified."""
        for kind, family in cls.table():
            if isinstance(exc, kind):
                return family
        return cls.INTERNAL


#: Longest string carried inside a refusal's details. A driver message, a path
#: or a SQL fragment is bounded by this, so one detail cannot become a page.
DETAIL_TEXT_LIMIT = 256

#: Keys, items per sequence, and nesting depth are bounded for the same reason:
#: the payload is rendered on every refusal path, including ones a peer's input
#: can reach.
DETAIL_KEYS_LIMIT = 16
DETAIL_ITEMS_LIMIT = 16
DETAIL_DEPTH_LIMIT = 2

#: Returned by the bounding walk for a value that has no place in the payload.
_OMITTED = object()


@dataclass(frozen=True)
class Refusal:
    """One refusal as every shell renders it: code, family, message, details.

    This is the app-facing contract, not an implementation detail. REST carries
    the family in its status code, MCP in the ``structuredContent`` of an
    ``isError`` result, a CLI in both its exit code and its ``--json`` error
    object. All of them project the same :class:`Refusal`, so a client that
    writes one decoder reads every surface.

    ``details`` are *declared*, not discovered: they come from what the error
    instance was constructed with (and, when the class declares an allow-list,
    only from that list), and the bounding walk below keeps them JSON-safe.
    Anything that is not a JSON primitive, sequence or mapping is dropped rather
    than stringified — a driver's exception text belongs in the log.
    """

    code: str
    family: ErrorFamily
    message: str
    details: Mapping[str, Any] = field(default_factory=dict)
    retry_after: float | None = None

    @classmethod
    def of(cls, exc: AgentplaneError) -> Refusal:
        """Project one error instance onto its wire value."""
        return cls(
            code=exc.code,
            family=exc.family,
            message=exc.message,
            details=cls.bound(exc.reported_details()),
            retry_after=exc.retry_after,
        )

    @classmethod
    def of_text(
        cls,
        code: str,
        family: ErrorFamily,
        message: str,
        *,
        details: Mapping[str, Any] | None = None,
    ) -> Refusal:
        """Build a refusal from its parts, bounding the details the same way.

        For a refusal a shell has to name itself — an unknown tool, arguments
        that never reached an action — where there is no error instance to
        project. Keeping one constructor means the bounding rules cannot be
        skipped on that path.
        """
        return cls(
            code=code,
            family=family,
            message=message,
            details=cls.bound(details),
        )

    def to_dict(self) -> dict[str, Any]:
        """The JSON object MCP and ``--json`` both emit."""
        payload: dict[str, Any] = {
            "code": self.code,
            "family": self.family.value,
            "message": self.message,
            "details": dict(self.details),
        }
        if self.retry_after is not None:
            payload["retry_after"] = self.retry_after
        return payload

    def sentence(self) -> str:
        """One human line, for a client that only prints text."""
        return f"{self.code}: {self.message}"

    @classmethod
    def bound(cls, details: Mapping[str, Any] | None) -> dict[str, Any]:
        """Normalise *details* into the payload's bounded, JSON-safe form."""
        if not details:
            return {}
        bounded: dict[str, Any] = {}
        for key, value in list(details.items())[:DETAIL_KEYS_LIMIT]:
            kept = cls.strip(value, DETAIL_DEPTH_LIMIT)
            if kept is not _OMITTED:
                bounded[str(key)[:DETAIL_TEXT_LIMIT]] = kept
        return bounded

    @classmethod
    def strip(cls, value: Any, depth: int) -> Any:
        """Keep what a refusal may carry, drop what only a log should see."""
        if value is None or isinstance(value, bool):
            return value
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            # NaN and the infinities have no JSON spelling, and an empty value
            # is not "0": they are dropped rather than coerced into a lie.
            return value if math.isfinite(value) else _OMITTED
        if isinstance(value, str):
            return value[:DETAIL_TEXT_LIMIT]
        if isinstance(value, (bytes, bytearray)):
            # Binary has no place in a refusal: it is either a secret or a
            # payload neither the message nor the caller can use.
            return _OMITTED
        if depth <= 0:
            return _OMITTED
        if isinstance(value, Mapping):
            nested: dict[str, Any] = {}
            for key, item in list(value.items())[:DETAIL_KEYS_LIMIT]:
                kept = cls.strip(item, depth - 1)
                if kept is not _OMITTED:
                    nested[str(key)[:DETAIL_TEXT_LIMIT]] = kept
            return nested
        if isinstance(value, Sequence):
            items: list[Any] = []
            for item in list(value)[:DETAIL_ITEMS_LIMIT]:
                kept = cls.strip(item, depth - 1)
                if kept is not _OMITTED:
                    items.append(kept)
            return items
        # An object the framework cannot vouch for (a driver handle, an
        # exception, a connection): its ``str`` is exactly the text that must
        # not leave the process.
        return _OMITTED


class AgentplaneError(Exception):
    """Base of the domain error layer.

    ``code`` is a class-level semantic tag shared across all shells. An
    instance carries a human message, optional machine-readable details and an
    optional retry hint.

    ``declared_details`` is optional and off by default: an application that
    knows which of its details are fit for a caller declares the allow-list on
    its error class, and the projection carries exactly those. Unset means
    "every key this instance was given", still bounded by :class:`Refusal`.
    """

    code: str = "internal_error"
    declared_details: frozenset[str] | None = None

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

    @property
    def family(self) -> ErrorFamily:
        """The family this instance falls into, read from its class chain."""
        return ErrorFamily.of(self)

    def reported_details(self) -> dict[str, Any]:
        """The details this instance may carry on the wire.

        The declared allow-list is applied here rather than in a shell: a shell
        that forgot it would leak, and every shell would have to remember.
        """
        declared = self.declared_details
        if declared is None:
            return dict(self.details)
        return {key: value for key, value in self.details.items() if key in declared}

    def refusal(self) -> Refusal:
        """This error as the shared refusal value the shells project."""
        return Refusal.of(self)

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
    declared_details: frozenset[str] | None = frozenset({"redirect_url"})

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


class DuplicateObject(AgentplaneError):
    """Creating an object that already exists (REST 409)."""

    code = "duplicate_resource"


class StateConflict(AgentplaneError):
    """The request contradicts the object's current state (REST 409)."""

    code = "conflict"


class RateLimited(AgentplaneError):
    """Too many requests in a window; may carry ``retry_after`` (REST 429).

    The base an application subclasses for its own over-quota refusal, keeping
    its own ``code``: "is this a rate limit" is answered here, by class, which
    is why the CLI exits ``6`` for any subclass rather than only for the code
    string ``rate_limited``. Retry semantics survive an app's vocabulary.
    """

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
