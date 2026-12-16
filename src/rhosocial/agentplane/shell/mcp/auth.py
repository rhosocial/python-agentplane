# src/rhosocial/agentplane/shell/mcp/auth.py

"""Adapter from the framework's Keycloak resolver to the SDK's TokenVerifier.

The adapter is a *credential source* as well as an SDK verifier, and it
delegates both jobs rather than reimplementing them:

* ``verify`` is the resolver's;
* ``verify_token`` is :func:`~rhosocial.agentplane.security.verifier.resolve_for_sdk`,
  which owns the request-scope memo and the ``AccessToken`` projection.

Doing the projection here instead would be a second implementation of the same
mapping, and the second one is always the copy that forgets the memo — making a
request verify the same signature twice, or (worse) mapping ``azp`` differently
so audit logs disagree about which client made a call.
"""

from __future__ import annotations

from typing import Any

from mcp.server.auth.provider import AccessToken

from ...security.base import Principal
from ...security.keycloak import AsyncKeycloakResolver
from ...security.verifier import resolve_for_sdk


class KeycloakTokenVerifier:
    """Verify a bearer token with the framework resolver and publish an AccessToken."""

    def __init__(self, resolver: AsyncKeycloakResolver) -> None:
        self._resolver = resolver

    @property
    def resolver(self) -> AsyncKeycloakResolver:
        return self._resolver

    def metadata(self) -> dict[str, Any] | None:
        """No discovery half of its own; the OAuth document is the verifier's.

        The Keycloak resolver knows an issuer, but this adapter is the SDK's
        entry point rather than the service's configuration: a service that
        wants an RFC 9728 document builds it from a
        :class:`~rhosocial.agentplane.security.verifier.JwtTokenVerifier`, which
        is the object that also knows the audience. Returning a half-document
        here would let a client discover an issuer whose tokens this adapter
        might not be configured to accept.
        """
        return None

    async def verify(self, token: str) -> Principal | None:
        return await self._resolver.resolve(token)

    async def verify_token(self, token: str) -> AccessToken | None:
        return await resolve_for_sdk(self, token)
