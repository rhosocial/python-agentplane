# src/rhosocial/agentplane/security/base.py

"""Track-neutral security value objects and pure validators.

Nothing here performs I/O, awaits, or reaches a protocol. The sync and async
resolver/limiter implementations live in their own modules and never import
each other.

:class:`Principal` deliberately carries both halves of an identity that the
four shells need: *who* the caller is (``subject``, which is the authorization
server's ``sub``) and *how* the credential was obtained (``client_id``,
``kind``, ``issuer``, ``resource``, ``expires_at``, ``token_id``). Keeping them
in one frozen object is what lets a JWT resource server, a static operator key
and a CLI session produce the same value — and therefore the same
authorization decision — without a translation layer that could disagree with
itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any, Literal, get_args

from ..errors import ValidationError

__all__ = [
    "Principal",
    "PrincipalKind",
    "RateLimit",
    "SELF_ISSUED",
    "validate_scope",
]

#: Who presented the credential: a person (``"user"``) or a machine acting on
#: its own (``"service"``). A closed vocabulary, because a third value would
#: silently acquire whichever behaviour the ``else`` branch happened to have.
PrincipalKind = Literal["user", "service"]

_PRINCIPAL_KINDS = frozenset(get_args(PrincipalKind))

_SCOPE_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*:[a-z][a-z0-9_]*$")
_UNITS = {"second": 1.0, "minute": 60.0, "hour": 3600.0}

#: ``client_id`` for a credential a service minted itself.  Not an empty
#: string: an empty ``client_id`` reads as "a client that failed to identify
#: itself", which is a different thing from "there is no client", and the two
#: show up differently when a log line is read six months later.
SELF_ISSUED = "self"


def validate_scope(scope: str) -> str:
    """Assert the ``<service>.<resource>:<action>`` shape and echo it back."""
    if not _SCOPE_RE.match(scope):
        raise ValidationError(
            f"scope {scope!r} does not match <service>.<resource>:<action>",
            details={"scope": scope, "pattern": _SCOPE_RE.pattern},
        )
    return scope


@dataclass(frozen=True)
class RateLimit:
    """A fixed-window allowance, e.g. ``2/second``."""

    limit: int
    window_seconds: float

    @classmethod
    def parse(cls, spec: str) -> RateLimit:
        try:
            count, period = spec.split("/", 1)
            limit = int(count)
            if period in _UNITS:
                window = _UNITS[period]
            elif period.endswith("s"):
                window = float(period[:-1])
            else:
                raise ValueError(period)
        except (ValueError, KeyError) as exc:
            raise ValidationError(f"invalid rate spec: {spec!r}") from exc
        if limit <= 0 or window <= 0:
            raise ValidationError(f"rate spec must be positive: {spec!r}")
        return cls(limit=limit, window_seconds=window)


def _empty_claims() -> Mapping[str, Any]:
    return MappingProxyType({})


@dataclass(frozen=True, init=False)
class Principal:
    """An authenticated caller, frozen because it is an authorization decision.

    :param subject: the authorization server's ``sub`` — the identity *outside*
        this service. Every per-user predicate is keyed on it.
    :param scopes: the scopes the credential carries.
    :param claims: the token's claims, when the credential was a JWT. Empty
        for credentials that were not tokens.
    :param rate: a per-principal allowance, when a feature declared one.
    :param client_id: which client presented the credential.  For a credential
        the service issued itself there is no client to name, so
        :data:`SELF_ISSUED`.
    :param kind: who presented the credential, ``"user"`` or ``"service"``.
        Defaults to ``"user"`` so every existing constructor keeps its meaning.
        **This is a fact about the credential's presenter, not a permission**:
        it is decided while verifying the credential and must never be taken
        from a request body or a tool argument. A caller that is not a person
        acts as a service principal, and user attribution for such a call
        happens only in the caller's audit.
    :param issuer: the authorization server that signed the credential. Unique
        per issuer per RFC 7662 §2.2, which is why it is part of the identity
        rather than a log field.
    :param resource: the RFC 8707 resource indicator the credential was issued
        for.
    :param expires_at: POSIX timestamp, or ``None`` for a non-expiring credential.
    :param token_id: the ``jti``, for correlating a request with the issuer's
        own logs. Never an authorization input.

    ``central_user_id`` is accepted as a keyword alias for ``subject`` and read
    back as a property. The two names are the same fact under two vocabularies
    — the service's own ("the central directory's user") and the framework's
    ("the subject of this credential") — and callers moving between them
    should not have to guess which one a constructor takes.

    :attr:`effective_subject` is the value ownership predicates and audit rows
    should use: for a service principal it is the client id, because the
    token's ``sub`` names the service-account user that the client owns.
    """

    subject: str
    scopes: frozenset[str]
    claims: Mapping[str, Any]
    rate: RateLimit | None
    client_id: str
    kind: PrincipalKind
    issuer: str
    resource: str
    expires_at: int | None
    token_id: str | None

    def __init__(
        self,
        subject: str | None = None,
        scopes: Iterable[str] = (),
        *,
        central_user_id: str | None = None,
        claims: Mapping[str, Any] | None = None,
        rate: RateLimit | None = None,
        client_id: str = SELF_ISSUED,
        kind: PrincipalKind = "user",
        issuer: str = "",
        resource: str = "",
        expires_at: int | None = None,
        token_id: str | None = None,
    ) -> None:
        resolved = subject if subject is not None else central_user_id
        if resolved is None:
            raise TypeError("Principal needs a subject (or central_user_id=...)")
        if kind not in _PRINCIPAL_KINDS:
            raise ValidationError(
                f"principal kind must be one of {sorted(_PRINCIPAL_KINDS)}: {kind!r}"
            )
        object.__setattr__(self, "subject", str(resolved))
        object.__setattr__(self, "scopes", frozenset(scopes))
        object.__setattr__(
            self,
            "claims",
            MappingProxyType(dict(claims)) if claims is not None else _empty_claims(),
        )
        object.__setattr__(self, "rate", rate)
        object.__setattr__(self, "client_id", client_id)
        object.__setattr__(self, "kind", kind)
        object.__setattr__(self, "issuer", issuer)
        object.__setattr__(self, "resource", resource)
        object.__setattr__(self, "expires_at", expires_at)
        object.__setattr__(self, "token_id", token_id)

    @property
    def central_user_id(self) -> str:
        """The ``sub`` under the vocabulary a resource server uses."""
        return self.subject

    @property
    def effective_subject(self) -> str:
        """The identity ownership and audit should key on.

        A user is identified by ``subject``. A service is identified by
        ``client_id``: its token's ``sub`` names the service-account user
        Keycloak created for the client, which is an implementation detail of
        that client, while the client id is the party that actually acts.

        ``subject`` is left untouched for protocol-level correlation; this
        property is the projection, not a rewrite of the credential.
        """
        if self.kind == "service":
            return self.client_id
        return self.subject

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes

    def __str__(self) -> str:  # pragma: no cover - display only
        return f"{self.subject} via {self.client_id}"
