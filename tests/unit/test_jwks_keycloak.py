# tests/unit/test_jwks_keycloak.py
from __future__ import annotations

import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from rhosocial.agentplane import KeycloakConfig, ValidationError
from rhosocial.agentplane.security.jwks import AsyncJwksCache
from rhosocial.agentplane.security.keycloak import AsyncKeycloakResolver

ISSUER = "https://keycloak.example.com/realms/rhosocial"
AUDIENCE = "agentplane"
JWKS_URI = "https://keycloak.example.com/realms/rhosocial/protocol/openid-connect/certs"
KID = "test-key"


def _keypair():
    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    jwk = RSAAlgorithm.to_jwk(private.public_key(), as_dict=True)
    jwk.update({"kid": KID, "alg": "RS256", "use": "sig"})
    return private, {"keys": [jwk]}


def _token(
    private,
    *,
    issuer: str = ISSUER,
    audience: str = AUDIENCE,
    kid: str | None = KID,
    scopes: str = "runs.runs:read",
    exp_delta: int = 300,
    alg: str = "RS256",
) -> str:
    headers = {"kid": kid} if kid else {}
    payload = {
        "iss": issuer,
        "aud": audience,
        "sub": "alice",
        "iat": int(time.time()),
        "exp": int(time.time()) + exp_delta,
        "scope": scopes,
    }
    key = private if alg == "RS256" else "x" * 32
    return jwt.encode(payload, key, algorithm=alg, headers=headers)


def _client(jwks: dict, counter: list[int] | None = None) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        if counter is not None:
            counter[0] += 1
        return httpx.Response(200, json=jwks, headers={"Cache-Control": "max-age=300"})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


class _Clock:
    def __init__(self) -> None:
        self.value = 0.0

    def __call__(self) -> float:
        return self.value


async def test_valid_token_resolves_principal() -> None:
    private, jwks = _keypair()
    cache = AsyncJwksCache(JWKS_URI, client=_client(jwks), clock=_Clock())
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=cache,
    )
    principal = await resolver.resolve(_token(private))
    assert principal is not None
    assert principal.subject == "alice"
    assert principal.scopes == frozenset({"runs.runs:read"})


async def test_wrong_issuer_or_audience_or_expiry_rejected() -> None:
    private, jwks = _keypair()
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=AsyncJwksCache(JWKS_URI, client=_client(jwks), clock=_Clock()),
    )
    assert await resolver.resolve(_token(private, issuer="https://evil.example")) is None
    assert await resolver.resolve(_token(private, audience="other")) is None
    assert await resolver.resolve(_token(private, exp_delta=-60)) is None


async def test_hs256_is_rejected() -> None:
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=AsyncJwksCache(JWKS_URI, client=_client({"keys": []}), clock=_Clock()),
    )
    assert await resolver.resolve(_token(None, alg="HS256")) is None


async def test_unknown_kid_refreshes_once() -> None:
    private, jwks = _keypair()
    counter = [0]
    cache = AsyncJwksCache(JWKS_URI, client=_client(jwks, counter), clock=_Clock())
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=cache,
    )
    token = _token(private, kid="missing")
    assert await resolver.resolve(token) is None
    assert await resolver.resolve(token) is None
    assert counter[0] <= 2


async def test_cache_survives_multiple_resolves() -> None:
    private, jwks = _keypair()
    counter = [0]
    cache = AsyncJwksCache(JWKS_URI, client=_client(jwks, counter), clock=_Clock())
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=cache,
    )
    for _ in range(3):
        assert await resolver.resolve(_token(private)) is not None
    assert counter[0] == 1


def test_keycloak_config_refuses_symmetric_algorithms() -> None:
    with pytest.raises(ValidationError):
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, algorithms=("HS256",))


async def test_keycloak_token_verifier_maps_access_token() -> None:
    from rhosocial.agentplane.shell.mcp.auth import KeycloakTokenVerifier

    private, jwks = _keypair()
    resolver = AsyncKeycloakResolver(
        KeycloakConfig(issuer=ISSUER, audience=AUDIENCE, jwks_uri=JWKS_URI),
        cache=AsyncJwksCache(JWKS_URI, client=_client(jwks), clock=_Clock()),
    )
    verifier = KeycloakTokenVerifier(resolver)
    token = _token(private, scopes="runs.runs:read runs.runs:write")
    access = await verifier.verify_token(token)
    assert access is not None
    assert access.subject == "alice"
    assert set(access.scopes) == {"runs.runs:read", "runs.runs:write"}
