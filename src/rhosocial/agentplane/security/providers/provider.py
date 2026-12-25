# src/rhosocial/agentplane/security/identity/provider.py
"""The identity provider: one interface, two complete implementations.

A surface asks the provider three questions and never branches on the
deployment mode: *who is this browser request*, *who is this bearer token*,
*what evidence backs a sensitive action*. The deployment assembles one
provider -- the standalone store or the console's Keycloak session -- and the
application injects the parts the framework cannot know: its directory mapping,
its scope table, its evidence thresholds and its actions.

The provider grants nothing and branches on nothing: it wraps the verifiers the
process already shares, so one deployment has one account source and one token
cache.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Callable

__all__ = ["IdentityKey", "IdentityProvider", "identity_key"]


@dataclass(frozen=True)
class IdentityKey:
    """The two stable halves of an identity: the issuer and its subject.

    A token is short-lived proof; the person behind it is named by claims that
    outlive it. Keying anything on the token string, an email or a session id
    would make a re-authorization look like a new person and orphan the old
    data.
    """

    issuer: str
    subject: str


def _text(value: Any) -> str | None:
    """``value`` when it is a non-blank string, ``None`` otherwise."""
    if isinstance(value, str) and value.strip():
        return value
    return None


def identity_key(source: Any) -> IdentityKey | None:
    """Map a verified principal or token to its ``(issuer, subject)`` key.

    Duck-typed on purpose: a claims mapping, the MCP SDK's ``AccessToken`` and
    any ``Principal`` expose the pair differently, and none of them is worth
    importing a library for. The claims win, then the principal's own fields;
    a missing half answers ``None`` rather than inventing an identity.
    """
    if source is None:
        return None

    claims: Mapping[str, Any] | None = None
    if isinstance(source, Mapping):
        claims = source
    else:
        candidate = getattr(source, "claims", None)
        if isinstance(candidate, Mapping):
            claims = candidate

    issuer = _text(claims.get("iss")) if claims is not None else None
    subject = _text(claims.get("sub")) if claims is not None else None
    if issuer is None:
        issuer = _text(getattr(source, "issuer", None))
    if subject is None:
        subject = _text(getattr(source, "central_user_id", None)) or _text(
            getattr(source, "subject", None)
        )

    if issuer is None or subject is None:
        return None
    return IdentityKey(issuer=issuer, subject=subject)


class IdentityProvider:
    """The deployment's identity: browser, credential, user row, evidence.

    Args:
        browser: Async ``request -> Principal | None``.
        credential: The object REST and MCP verify tokens with; it exposes
            ``verify_token(token)`` in the SDK's shape.
        directory: Resolves ``(issuer, subject)`` to the application's user row.
        evidence: Async ``principal -> None`` that raises the framework's
            reauthentication refusal when a sensitive action needs fresher proof.
        login_surface: A mountable sign-in router when the deployment owns the
            sign-in, else ``None``.
        login_path: Where anonymous browsers are sent; empty when another
            application owns the sign-in.
    """

    def __init__(
        self,
        *,
        browser: Callable[[Any], Any] | None,
        credential: Any,
        directory: Any,
        evidence: Callable[[Any], Any],
        login_surface: Any | None = None,
        login_path: str = "",
    ) -> None:
        self._browser = browser
        self._credential = credential
        self._directory = directory
        self._evidence = evidence
        self.login_surface = login_surface
        self.login_path = login_path

    async def authenticate_browser(self, request: Any) -> Any | None:
        """Resolve the browser's session, or ``None``."""
        if self._browser is None:
            return None
        return await self._browser(request)

    @property
    def credential_verifier(self) -> Any:
        """The verifier REST and MCP hand tokens to (the SDK's shape)."""
        return self._credential

    async def resolve_user(self, principal: Any) -> Any | None:
        """The application's user row for this principal, or ``None``."""
        key = identity_key(principal)
        if key is None or self._directory is None:
            return None
        return await self._directory.resolve(key.issuer, key.subject)

    async def evidence(self, principal: Any) -> None:
        """Refuse a sensitive action without recent enough authentication."""
        await self._evidence(principal)


class LocalIdentityProvider(IdentityProvider):
    """The standalone suite: a local session, local tokens, session-age evidence.

    Assembled by the deployment from the application's own login surface and
    the optional ``rhosocial.user`` identity; the framework owns the shape, not
    the store.
    """

    mode = "local"


class ConsoleIdentityProvider(IdentityProvider):
    """The console suite: the shared Keycloak cookie, a JWKS verifier.

    Assembled from the deployment's issuer/audience and browser cookie adapter;
    the framework never calls the issuer on a request path.
    """

    mode = "agentplane"
