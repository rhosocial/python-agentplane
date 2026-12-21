# tests/unit/security/test_principal_kind.py
"""Who presented the credential: a person or a service.

Every claim here is fabricated. The resolver runs against the unit suite's
in-process signing key and fake JWKS, so nothing in this file needs a live
Keycloak or the network.

The two properties that matter are asymmetric on purpose: a real user token
must never become a service, and a recognisable service token must not stay a
user. A test for only one of them would pass with the rule inverted.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest

from rhosocial.agentplane import SELF_ISSUED, Principal, ValidationError
from rhosocial.agentplane.security.jwks import AsyncJwksCache
from rhosocial.agentplane.security.keycloak import AsyncKeycloakResolver, KeycloakConfig
from tests.unit.conftest import ISSUER, JWKS_URI, RESOURCE, FakeJwks, SigningKey


def _resolver(
    fake_jwks: FakeJwks,
    clock: Callable[[], float],
    **config: Any,
) -> AsyncKeycloakResolver:
    options: dict[str, Any] = {
        "issuer": ISSUER,
        "audience": RESOURCE,
        "jwks_uri": JWKS_URI,
        # The unit suite's in-process key is an EC key.
        "algorithms": ("ES256",),
    }
    options.update(config)
    cache = AsyncJwksCache(JWKS_URI, fetch=fake_jwks.fetch, clock=clock)
    return AsyncKeycloakResolver(KeycloakConfig(**options), cache=cache)


def _token(signing_key: SigningKey, **extra: Any) -> str:
    return signing_key.sign(extra=extra)


# -- Principal itself ----------------------------------------------------


def test_the_default_kind_is_user() -> None:
    principal = Principal(subject="u-1", client_id="web-ui")

    assert principal.kind == "user"
    assert principal.effective_subject == "u-1"


def test_a_service_principal_is_identified_by_its_client() -> None:
    principal = Principal(subject="sa-uuid", client_id="reporting-bot", kind="service")

    assert principal.kind == "service"
    assert principal.subject == "sa-uuid"
    assert principal.effective_subject == "reporting-bot"


def test_the_central_user_id_alias_is_unchanged() -> None:
    principal = Principal(central_user_id="u-2")

    assert principal.subject == "u-2"
    assert principal.central_user_id == "u-2"
    assert principal.kind == "user"


def test_an_unknown_kind_is_rejected() -> None:
    with pytest.raises(ValidationError, match="principal kind"):
        Principal(subject="u-1", kind="robot")  # type: ignore[arg-type]


# -- Keycloak claim mapping ----------------------------------------------


async def test_a_user_token_is_a_user_and_takes_its_client_from_azp(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock)
    principal = await resolver.resolve(
        _token(signing_key, azp="web-ui", preferred_username="alice")
    )

    assert principal is not None
    assert principal.kind == "user"
    assert principal.client_id == "web-ui"
    assert principal.effective_subject == principal.subject == "u-123"


async def test_a_keycloak_service_account_token_is_a_service(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock)
    principal = await resolver.resolve(
        _token(
            signing_key,
            sub="9e6d6d3a-service-account-uuid",
            azp="reporting-bot",
            preferred_username="service-account-reporting-bot",
        )
    )

    assert principal is not None
    assert principal.kind == "service"
    assert principal.client_id == "reporting-bot"
    assert principal.effective_subject == "reporting-bot"
    # The raw sub is kept for protocol-level correlation.
    assert principal.subject == "9e6d6d3a-service-account-uuid"


async def test_an_unknown_azp_keeps_the_current_behaviour(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock)
    principal = await resolver.resolve(_token(signing_key, azp="some-ui"))

    assert principal is not None
    assert principal.kind == "user"
    assert principal.client_id == "some-ui"
    assert principal.effective_subject == principal.subject


async def test_a_token_without_azp_is_self_issued(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock)
    principal = await resolver.resolve(_token(signing_key))

    assert principal is not None
    assert principal.client_id == SELF_ISSUED
    assert principal.kind == "user"


async def test_a_configured_service_client_is_a_service(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock, service_client_ids=frozenset({"ci-runner"}))
    principal = await resolver.resolve(
        _token(signing_key, azp="ci-runner", preferred_username="ci-runner")
    )

    assert principal is not None
    assert principal.kind == "service"
    assert principal.effective_subject == "ci-runner"


async def test_the_service_account_heuristic_can_be_disabled(
    signing_key: SigningKey, fake_jwks: FakeJwks, clock: Callable[[], float]
) -> None:
    resolver = _resolver(fake_jwks, clock, detect_service_accounts=False)
    principal = await resolver.resolve(
        _token(signing_key, azp="reporting-bot", preferred_username="service-account-reporting-bot")
    )

    assert principal is not None
    assert principal.kind == "user"


@pytest.mark.parametrize(
    "extra",
    [
        {"azp": 123},
        {"azp": ""},
        {"azp": ["web-ui"]},
        {"preferred_username": ["service-account-x"]},
        {"preferred_username": 42},
        {"preferred_username": ""},
    ],
)
async def test_malformed_claims_do_not_raise(
    signing_key: SigningKey,
    fake_jwks: FakeJwks,
    clock: Callable[[], float],
    extra: dict[str, Any],
) -> None:
    resolver = _resolver(fake_jwks, clock)
    principal = await resolver.resolve(_token(signing_key, **extra))

    assert principal is not None
    assert principal.kind == "user"
    assert principal.client_id == SELF_ISSUED


def test_service_client_ids_are_normalised() -> None:
    config = KeycloakConfig(
        issuer=ISSUER,
        audience=RESOURCE,
        service_client_ids=["a", "b"],  # type: ignore[arg-type]
    )

    assert config.service_client_ids == frozenset({"a", "b"})


def test_service_client_ids_refuse_a_bare_string() -> None:
    with pytest.raises(ValidationError, match="service_client_ids"):
        KeycloakConfig(
            issuer=ISSUER,
            audience=RESOURCE,
            service_client_ids="a",  # type: ignore[arg-type]
        )
