# src/rhosocial/agentplane/shell/mcp/auth.py

"""Adapter from the framework's Keycloak resolver to the SDK's TokenVerifier."""

from __future__ import annotations

from mcp.server.auth.provider import AccessToken

from ...security.keycloak import AsyncKeycloakResolver


class KeycloakTokenVerifier:
    """Verify a bearer token with the framework resolver and publish an AccessToken."""

    def __init__(self, resolver: AsyncKeycloakResolver) -> None:
        self._resolver = resolver

    async def verify_token(self, token: str) -> AccessToken | None:
        principal = await self._resolver.resolve(token)
        if principal is None:
            return None
        claims = dict(principal.claims)
        expires = claims.get("exp")
        client_id = claims.get("azp") or claims.get("client_id") or principal.subject
        return AccessToken(
            token=token,
            client_id=str(client_id),
            scopes=list(principal.scopes),
            expires_at=int(expires) if isinstance(expires, (int, float)) else None,
            subject=principal.subject,
            claims=claims,
        )
