# src/rhosocial/agentplane/security/keycloak.py

"""Keycloak resource-server resolver: local JWKS verification, no issuer round-trip.

This is the async half of the identity seam. It maps a verified Keycloak access
token to a :class:`Principal`; token issuance remains Keycloak's job.
"""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

import jwt

from ..errors import ValidationError
from .base import Principal
from .jwks import AsyncJwksCache


@dataclass(frozen=True)
class KeycloakConfig:
    issuer: str
    audience: str | tuple[str, ...]
    jwks_uri: str | None = None
    algorithms: tuple[str, ...] = ("RS256",)
    leeway_seconds: int = 0
    require_subject: bool = True

    def __post_init__(self) -> None:
        if not self.issuer:
            raise ValidationError("keycloak issuer is required")
        if not self.audience:
            raise ValidationError("keycloak audience is required")
        if not self.algorithms:
            raise ValidationError("at least one algorithm must be allowed")
        for algorithm in self.algorithms:
            upper = algorithm.upper()
            if upper == "NONE" or upper.startswith("HS"):
                raise ValidationError(
                    f"algorithm {algorithm!r} is refused: a JWKS publishes public "
                    "keys, so HS/none is the algorithm-confusion forgery"
                )

    @property
    def resolved_jwks_uri(self) -> str:
        if self.jwks_uri:
            return self.jwks_uri
        return self.issuer.rstrip("/") + "/protocol/openid-connect/certs"


class AsyncKeycloakResolver:
    """Resolve a Keycloak bearer token into a Principal, locally."""

    def __init__(
        self,
        config: KeycloakConfig,
        *,
        cache: AsyncJwksCache | None = None,
    ) -> None:
        self._config = config
        self._cache = cache or AsyncJwksCache(config.resolved_jwks_uri)

    @property
    def config(self) -> KeycloakConfig:
        return self._config

    async def aclose(self) -> None:
        await self._cache.aclose()

    async def resolve(self, credential: str | None) -> Principal | None:
        if not credential:
            return None
        try:
            header = jwt.get_unverified_header(credential)
        except jwt.PyJWTError:
            return None
        algorithm = header.get("alg")
        if algorithm not in self._config.algorithms:
            return None

        kid = header.get("kid")
        key = await self._cache.get_key(str(kid) if kid else None)
        if key is None:
            return None

        required = ["exp", "iss", "aud"]
        if self._config.require_subject:
            required.append("sub")
        try:
            claims: dict[str, Any] = jwt.decode(
                credential,
                key.key,
                algorithms=list(self._config.algorithms),
                audience=self._config.audience,
                issuer=self._config.issuer,
                leeway=self._config.leeway_seconds,
                options={"require": required},
            )
        except jwt.PyJWTError:
            return None

        subject = claims.get("sub")
        if subject is None:
            return None
        scope = claims.get("scope") or claims.get("scp") or ""
        if isinstance(scope, (list, tuple)):
            scope = " ".join(str(item) for item in scope)
        return Principal(
            subject=str(subject),
            scopes=frozenset(str(scope).split()),
            claims=MappingProxyType(dict(claims)),
        )
