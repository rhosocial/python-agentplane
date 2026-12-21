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
from .base import SELF_ISSUED, Principal, PrincipalKind
from .jwks import AsyncJwksCache

#: Keycloak names a client's service-account user exactly
#: ``service-account-<client-id>``. Recognising that prefix is therefore a
#: statement about the token's presenter, not a guess from its scopes.
SERVICE_ACCOUNT_USERNAME_PREFIX = "service-account-"


@dataclass(frozen=True)
class KeycloakConfig:
    """What verifying a Keycloak access token requires.

    :param issuer: the realm URL; ``iss`` must equal it.
    :param audience: accepted ``aud`` value(s).
    :param jwks_uri: where the realm publishes its keys. Derived from *issuer*
        when omitted.
    :param algorithms: accepted asymmetric signing algorithms.
    :param leeway_seconds: clock-skew tolerance.
    :param require_subject: reject a token without ``sub``.
    :param service_client_ids: ``azp`` values this deployment knows to be
        machine clients. Empty by default: naming them is a deployment fact,
        not something the framework can infer.
    :param detect_service_accounts: apply Keycloak's service-account naming
        convention (``preferred_username`` starting with
        ``service-account-``) to classify a token as a service principal. On by
        default because that convention is Keycloak's own, so it identifies a
        client-credentials token without a per-deployment list; a deployment
        may turn it off if its realm contains a *user* named that way.
    """

    issuer: str
    audience: str | tuple[str, ...]
    jwks_uri: str | None = None
    algorithms: tuple[str, ...] = ("RS256",)
    leeway_seconds: int = 0
    require_subject: bool = True
    service_client_ids: frozenset[str] = frozenset()
    detect_service_accounts: bool = True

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
        raw_ids = self.service_client_ids
        if isinstance(raw_ids, str):
            raise ValidationError(
                "service_client_ids must be a collection of client ids, not a string"
            )
        client_ids = frozenset(raw_ids)
        for client_id in client_ids:
            if not isinstance(client_id, str) or not client_id:
                raise ValidationError(
                    f"service_client_ids entries must be non-empty strings: {client_id!r}"
                )
        object.__setattr__(self, "service_client_ids", client_ids)

    @property
    def resolved_jwks_uri(self) -> str:
        if self.jwks_uri:
            return self.jwks_uri
        return self.issuer.rstrip("/") + "/protocol/openid-connect/certs"

    def principal_kind(
        self, *, client_id: str, preferred_username: str | None = None
    ) -> PrincipalKind:
        """Classify the presenter of a verified credential as user or service.

        Two positive signals, either of which makes the caller a service:

        1. ``client_id`` is listed in :attr:`service_client_ids` — the
           deployment has named this machine client explicitly.
        2. :attr:`detect_service_accounts` is on and ``preferred_username``
           starts with ``service-account-`` — Keycloak's service-account
           convention, which a client-credentials token always carries.

        Both are positive-only, so an absent or unrecognised value answers
        ``"user"``: a real user token is never downgraded to service. The
        converse is the limit of local knowledge: a service token that
        carries neither signal is indistinguishable from a user token and is
        treated as one here, which is why deployments that use machine
        clients should list them.
        """
        if client_id in self.service_client_ids:
            return "service"
        if (
            self.detect_service_accounts
            and isinstance(preferred_username, str)
            and preferred_username.startswith(SERVICE_ACCOUNT_USERNAME_PREFIX)
        ):
            return "service"
        return "user"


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
        """Map a verified Keycloak access token to a :class:`Principal`.

        ``client_id`` comes from ``azp`` (the OIDC spelling for the client the
        token was issued to), or :data:`SELF_ISSUED` when the claim is absent
        or not a non-empty string. The principal kind is then decided by
        :meth:`KeycloakConfig.principal_kind`, never from the token's scopes or
        any caller-supplied value.
        """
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
        azp = claims.get("azp")
        client_id = azp if isinstance(azp, str) and azp else SELF_ISSUED
        preferred_username = claims.get("preferred_username")
        return Principal(
            subject=str(subject),
            scopes=frozenset(str(scope).split()),
            claims=MappingProxyType(dict(claims)),
            client_id=client_id,
            kind=self._config.principal_kind(
                client_id=client_id,
                preferred_username=(
                    preferred_username if isinstance(preferred_username, str) else None
                ),
            ),
        )
