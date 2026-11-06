# src/rhosocial/agentplane/security/identity.py

"""Identity semantics shared by every shell.

One resolution step, one answer: :class:`AccessContext`. Shells differ only
in where the presented token travels (REST header, MCP metadata, CLI
argument) and in nothing else -- the same provider answers in every shell,
which is what makes four-protocol identity "one thing".

Scope vocabulary is the contracts': ``<service>.<resource>:<action>``
(bottom-hyphen lowercase); validate at the edge with :func:`validate_scope`
so a malformed scope can never enter an ACL (v0 frozen-surface).
"""

from __future__ import annotations

import re
import secrets
from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..core.errors import Unauthenticated, ValidationError

_SCOPE_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*:[a-z][a-z0-9_]*$")

#: Subject recorded in dev mode, where no credential discipline applies.
DEV_MODE_SUBJECT = "dev-operator"

#: What a dev-mode operator may do. Aimed at local development only.
DEV_SCOPES = frozenset({"*"})


@dataclass(frozen=True)
class AccessContext:
    """The resolved answer to "who is calling, and what may they do"."""

    subject: str
    scopes: frozenset[str] = field(default_factory=frozenset)
    #: How identity was established, e.g. "fixed_token" / "dev_mode".
    #: KeycloakIdentity (A2) adds "keycloak". Debug-facing only.
    method: str = "unknown"

    def may(self, scope: str) -> bool:
        """Check one scope. ``*`` grants everything; otherwise exact match."""
        return "*" in self.scopes or scope in self.scopes


def validate_scope(scope: str) -> str:
    """Assert the scope shape and echo it back.

    Raises :class:`~.core.errors.ValidationError` on malformation so an ACL
    is never built from text nobody agreed got parsed.
    """
    if not _SCOPE_RE.match(scope):
        raise ValidationError(
            f"scope {scope!r} does not match <service>.<resource>:<action>",
            details={"scope": scope, "pattern": _SCOPE_RE.pattern},
        )
    return scope


class IdentityProvider(ABC):
    """Resolve a presented token into an :class:`AccessContext`.

    The abstract seam under both ``FixedTokenIdentity`` (v0) and
    ``KeycloakIdentity`` (A2). Raises :class:`~.core.errors.Unauthenticated`
    when nothing usable was presented.
    """

    @abstractmethod
    async def resolve(self, token: str | None) -> AccessContext:
        """Resolve or raise. ``None`` is a valid input meaning "no token"."""


class FixedTokenIdentity(IdentityProvider):
    """One deployment-wide bearer token, the tracker's verified baseline.

    An empty configured token *is* the local-development mode: every caller
    -- including one with no header at all -- resolves as the dev operator
    with dev scopes, and the shells print a warning when run that way.
    That matches the tracker's deployment knowledge: "" never means "accept
    the empty header as a credential".
    """

    method = "fixed_token"

    def __init__(
        self,
        configured_token: str,
        scopes: frozenset[str] | set[str],
    ) -> None:
        self._configured_token = configured_token
        self._scopes = frozenset(scopes)

    @property
    def dev_mode(self) -> bool:
        return not self._configured_token

    async def resolve(self, token: str | None) -> AccessContext:
        if self.dev_mode:
            return AccessContext(subject=DEV_MODE_SUBJECT, scopes=DEV_SCOPES, method="dev_mode")
        if not token:
            raise Unauthenticated("missing bearer credential")
        if not secrets.compare_digest(token, self._configured_token):
            raise Unauthenticated("invalid credential")
        return AccessContext(subject=self.method, scopes=self._scopes, method=self.method)
