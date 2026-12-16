# tests/unit/security/test_verifier.py
"""Token verification: the algorithm, audience, issuer and expiry rejections.

Each is a separate test on purpose. A single "rejects bad tokens" test that
moved ``aud`` and ``iss`` into one case would keep passing after either
regression, and those two regressions are the ones that let one service's token
open another's data.
"""

from __future__ import annotations

import time

import jwt
import pytest
from mcp.server.auth.provider import AccessToken

from rhosocial.agentplane import (
    ConfigurationError,
    JwksCache,
    JwtTokenVerifier,
    ScopeSet,
    ServiceConfig,
    Unauthenticated,
    parse_bearer,
)
from rhosocial.agentplane.security.verifier import (
    clear_verified,
    publish_verified,
    take_verified,
)
from tests.unit.conftest import ISSUER, JWKS_URI, RESOURCE, FakeJwks, SigningKey


@pytest.fixture
def config() -> ServiceConfig:
    from rhosocial.agentplane import NO_SCOPE

    return ServiceConfig(
        resource=RESOURCE,
        scopes=["schedules:read", "schedules:write"],
        tool_scopes={
            "whoami": NO_SCOPE,
            "list_schedules": "schedules:read",
            "create_schedule": "schedules:write",
        },
    )


@pytest.fixture
def verifier(config: ServiceConfig, fake_jwks: FakeJwks, clock) -> JwtTokenVerifier:
    cache = JwksCache(JWKS_URI, fetch=fake_jwks.fetch, clock=clock)
    return JwtTokenVerifier(
        cache,
        issuer=ISSUER,
        resource=RESOURCE,
        scope_set=config.policy.vocabulary,
    )


async def test_a_valid_token_verifies(verifier, signing_key: SigningKey) -> None:
    principal = await verifier.verify(signing_key.sign(scope="schedules:read schedules:write"))

    assert principal.central_user_id == "u-123"
    assert principal.client_id == "opencode"
    assert principal.scopes == frozenset({"schedules:read", "schedules:write"})
    assert principal.issuer == ISSUER
    assert principal.token_id == "jti-1"
    assert principal.expires_at is not None


async def test_verify_token_returns_the_sdk_shape(verifier, signing_key: SigningKey) -> None:
    record = await verifier.verify_token(signing_key.sign())

    assert record is not None
    assert record.subject == "u-123"
    assert record.client_id == "opencode"
    assert record.resource == RESOURCE
    assert record.claims["iss"] == ISSUER


async def test_hs256_is_refused_without_touching_the_cache(clock, signing_key) -> None:
    """Algorithm confusion: a JWKS serves public keys, so an HMAC secret
    derived from one is the textbook forgery. The check must precede key
    lookup, or a caller can aim a forgery at the cache."""
    fake = FakeJwks(keys=[])
    cache = JwksCache(JWKS_URI, fetch=fake.fetch, clock=clock)
    verifier = JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE)

    forged = jwt.encode(
        {"iss": ISSUER, "sub": "attacker", "aud": RESOURCE, "exp": int(time.time()) + 60},
        "a-secret-long-enough-to-avoid-the-warning",
        algorithm="HS256",
        headers={"kid": "key-1"},
    )

    with pytest.raises(Unauthenticated, match="not accepted"):
        await verifier.verify(forged)
    assert fake.calls == 0, "an HS256 token must be refused before any key lookup"


@pytest.mark.parametrize("algorithm", ["HS256", "none"])
def test_a_symmetric_algorithm_cannot_be_configured_in(algorithm: str) -> None:
    cache = JwksCache(JWKS_URI, fetch=None)
    with pytest.raises(ValueError, match="algorithm-confusion"):
        JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE, algorithms=(algorithm,))


async def test_alg_none_is_refused() -> None:
    verifier = JwtTokenVerifier(JwksCache(JWKS_URI, fetch=None), issuer=ISSUER, resource=RESOURCE)
    unverified = jwt.encode(
        {"iss": ISSUER, "sub": "attacker", "aud": RESOURCE, "exp": int(time.time()) + 60},
        key="",
        algorithm="none",
    )

    with pytest.raises(Unauthenticated, match="not accepted"):
        await verifier.verify(unverified)


async def test_wrong_audience_is_rejected(verifier, signing_key: SigningKey) -> None:
    """This is the check that separates two services — not a table prefix."""
    token = signing_key.sign(audience="https://finance.example.com/mcp")

    with pytest.raises(Unauthenticated, match="aud does not match"):
        await verifier.verify(token)


async def test_wrong_issuer_is_rejected(verifier, signing_key: SigningKey) -> None:
    token = signing_key.sign(issuer="https://evil.example.com")

    with pytest.raises(Unauthenticated, match="iss is not"):
        await verifier.verify(token)


async def test_expired_token_is_rejected(verifier, signing_key: SigningKey) -> None:
    token = signing_key.sign(issued_ago=4000, expires_in=10)

    with pytest.raises(Unauthenticated, match="expired"):
        await verifier.verify(token)


async def test_token_signed_by_another_key_is_rejected(clock, signing_key: SigningKey) -> None:
    from cryptography.hazmat.primitives.asymmetric import ec

    impostor = SigningKey(kid="rogue", private=ec.generate_private_key(ec.SECP256R1()))
    fake = FakeJwks(keys=[signing_key])
    verifier = JwtTokenVerifier(
        JwksCache(JWKS_URI, fetch=fake.fetch, clock=clock),
        issuer=ISSUER,
        resource=RESOURCE,
    )

    forged = impostor.sign(audience=RESOURCE)
    # Re-label it as the published kid: the attacker knows the kid, the AS's kid
    # is public.
    claims = jwt.decode(forged, options={"verify_signature": False})
    relabelled = jwt.encode(claims, impostor.private, algorithm="ES256", headers={"kid": "key-1"})

    with pytest.raises(Unauthenticated, match="signature does not verify"):
        await verifier.verify(relabelled)


async def test_token_without_sub_is_rejected(clock, signing_key: SigningKey) -> None:
    cache = JwksCache(JWKS_URI, fetch=FakeJwks(keys=[signing_key]).fetch, clock=clock)
    verifier = JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE)
    token = jwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "exp": int(time.time()) + 60},
        signing_key.private,
        algorithm="ES256",
        headers={"kid": "key-1"},
    )

    with pytest.raises(Unauthenticated, match="no sub claim"):
        await verifier.verify(token)


async def test_a_service_without_user_data_may_drop_the_subject_rule(
    clock, signing_key: SigningKey
) -> None:
    cache = JwksCache(JWKS_URI, fetch=FakeJwks(keys=[signing_key]).fetch, clock=clock)
    verifier = JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE, require_subject=False)
    token = jwt.encode(
        {"iss": ISSUER, "aud": RESOURCE, "exp": int(time.time()) + 60},
        signing_key.private,
        algorithm="ES256",
        headers={"kid": "key-1"},
    )

    principal = await verifier.verify(token)

    assert principal.subject == ""


async def test_unknown_scope_is_dropped_not_fatal(verifier, signing_key: SigningKey) -> None:
    """A token issued for several resources carries scopes this service has
    never heard of. Rejecting the whole token would break a valid call."""
    token = signing_key.sign(scope="schedules:read finance:transfer")

    principal = await verifier.verify(token)

    assert principal.scopes == frozenset({"schedules:read"})


async def test_azp_is_read_when_client_id_is_absent(clock, signing_key) -> None:
    cache = JwksCache(JWKS_URI, fetch=FakeJwks(keys=[signing_key]).fetch, clock=clock)
    verifier = JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE)
    token = jwt.encode(
        {
            "iss": ISSUER,
            "sub": "u-1",
            "aud": RESOURCE,
            "azp": "cursor",
            "exp": int(time.time()) + 60,
        },
        signing_key.private,
        algorithm="ES256",
        headers={"kid": "key-1"},
    )

    principal = await verifier.verify(token)

    assert principal.client_id == "cursor"


async def test_garbage_is_rejected_without_a_diagnosis(verifier) -> None:
    """Not parseable as a JWT is not "a token with a mistake" — there is no
    claim to name, so the answer is simply `None`."""
    for token in ("", "   ", "not-a-jwt", "a.b", "a.b.c.d.e"):
        assert await verifier.verify(token) is None
        assert await verifier.verify_token(token) is None


async def test_key_unavailable_does_not_verify(clock, signing_key: SigningKey) -> None:
    """A verifier with no key material is a deployment problem, and the message
    must not tell an operator to rotate a credential."""
    fake = FakeJwks(keys=[])
    fake.fail_with = OSError("down")
    cache = JwksCache(JWKS_URI, fetch=fake.fetch, clock=clock)
    verifier = JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE)
    token = signing_key.sign()

    with pytest.raises(Unauthenticated, match="signing key unavailable"):
        await verifier.verify(token)
    assert await verifier.verify_token(token) is None


async def test_verify_token_returns_none_on_every_rejection(
    verifier, signing_key: SigningKey
) -> None:
    """The SDK's contract is `None`; a raised error would have to be converted
    back into it, and somewhere in that conversion a 401 would lose its
    challenge header."""
    for token in (
        signing_key.sign(issuer="https://evil.example.com"),
        signing_key.sign(audience="https://other.example.com/mcp"),
        signing_key.sign(issued_ago=4000, expires_in=1),
    ):
        assert await verifier.verify_token(token) is None


async def test_explicit_audience_overrides_the_resource_default(
    clock, signing_key: SigningKey
) -> None:
    cache = JwksCache(JWKS_URI, fetch=FakeJwks(keys=[signing_key]).fetch, clock=clock)
    verifier = JwtTokenVerifier(
        cache, issuer=ISSUER, resource=RESOURCE, audience=["api://calendar"]
    )

    principal = await verifier.verify(signing_key.sign(audience="api://calendar"))

    assert principal.central_user_id == "u-123"
    assert verifier.audience == ("api://calendar",)


def test_verifier_requires_issuer_and_resource() -> None:
    cache = JwksCache(JWKS_URI, fetch=None)
    with pytest.raises(ValueError, match="issuer is required"):
        JwtTokenVerifier(cache, issuer="", resource=RESOURCE)
    with pytest.raises(ValueError, match="resource is required"):
        JwtTokenVerifier(cache, issuer=ISSUER, resource="")


def test_verifier_requires_at_least_one_algorithm() -> None:
    cache = JwksCache(JWKS_URI, fetch=None)
    with pytest.raises(ValueError, match="at least one algorithm"):
        JwtTokenVerifier(cache, issuer=ISSUER, resource=RESOURCE, algorithms=())


def test_an_http_resource_is_refused_except_on_loopback() -> None:
    cache = JwksCache(JWKS_URI, fetch=None)
    with pytest.raises(ConfigurationError, match="not https"):
        JwtTokenVerifier(cache, issuer=ISSUER, resource="http://calendar.example.com/mcp")
    # Behind a proxy the resource may be relative, and loopback http is a
    # development deployment.
    assert JwtTokenVerifier(cache, issuer=ISSUER, resource="/mcp")
    assert JwtTokenVerifier(cache, issuer=ISSUER, resource="http://127.0.0.1:8000/mcp")


async def test_a_verifier_with_no_cache_fails_closed(signing_key: SigningKey) -> None:
    verifier = JwtTokenVerifier(None, issuer=ISSUER, resource=RESOURCE)

    with pytest.raises(Unauthenticated, match="signing key unavailable"):
        await verifier.verify(signing_key.sign())
    assert verifier.metadata() == {"authorization_servers": [ISSUER]}


def test_scope_set_defaults_to_every_scope_when_not_configured(
    clock, signing_key: SigningKey
) -> None:
    """Without a vocabulary the verifier carries the token's scopes through.

    A service with no declared vocabulary has no scope decision to make, so
    dropping scopes here would deny every tool instead of none.
    """
    verifier = JwtTokenVerifier(JwksCache(JWKS_URI, fetch=None), issuer=ISSUER, resource=RESOURCE)
    assert verifier._scopes is None
    assert verifier._accepted_scopes({"scope": "a:read b:write"}) == frozenset(
        {"a:read", "b:write"}
    )


def test_a_declared_vocabulary_filters_the_token() -> None:
    verifier = JwtTokenVerifier(
        None,
        issuer=ISSUER,
        resource=RESOURCE,
        scope_set=ScopeSet(["a:read"]),
    )
    assert verifier._accepted_scopes({"scope": "a:read z:drop"}) == frozenset({"a:read"})


# -- the request-scope memo ------------------------------------------------


async def test_the_memo_is_keyed_on_the_exact_credential() -> None:
    """A memo keyed on anything weaker would let one caller's resolution answer
    another's."""
    record = AccessToken(token="a", client_id="c", scopes=[], subject="u-1")
    token = publish_verified("credential-a", record)

    assert take_verified("credential-b") is None
    assert take_verified("credential-a") is record
    assert take_verified("credential-a") is None, "a memo is consumed on read"

    clear_verified(token)


async def test_a_published_resolution_answers_the_sdk_without_reverifying(
    verifier: JwtTokenVerifier,
) -> None:
    """The middleware resolves first; the SDK's backend then hits the memo.

    Publishing a record for a string that is not even a JWT proves the memo is
    consulted before verification: a real lookup would answer ``None``.
    """
    record = AccessToken(token="shared", client_id="c", scopes=[], subject="u-1")
    token = publish_verified("shared", record)
    try:
        assert await verifier.verify_token("shared") is record
    finally:
        clear_verified(token)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("Bearer abc", "abc"),
        ("bearer abc", "abc"),
        ("BEARER  abc  ", "abc"),
        ("Bearer ", None),
        ("Basic abc", None),
        ("abc", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_bearer(header: str | None, expected: str | None) -> None:
    assert parse_bearer(header) == expected
