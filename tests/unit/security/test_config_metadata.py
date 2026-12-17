# tests/unit/security/test_config_metadata.py
"""The service configuration and the RFC 9728 document that starts discovery.

Every remote MCP client — OpenCode, Cursor, Claude Code, Codex — begins an
authentication flow by reading this document. A field that is wrong here does
not produce an error a user can see; it produces an agent that cannot be
logged in at all.
"""

from __future__ import annotations

import pytest

from rhosocial.agentplane import (
    MCP_PATH,
    PRM_PATH,
    ConfigurationError,
    JwtTokenVerifier,
    OAuthConfig,
    OAuthSettings,
    ServiceConfig,
    protected_resource_metadata,
    protected_resource_metadata_url,
    resource_metadata_challenge,
    scope_challenge,
)
from rhosocial.agentplane.deploy.security import from_env, oauth_settings_from_env
from tests.unit.conftest import ISSUER, JWKS_URI, RESOURCE


@pytest.fixture
def config() -> ServiceConfig:
    return ServiceConfig(
        resource=RESOURCE,
        scopes=["schedules:read", "schedules:write"],
        tool_scopes={
            "whoami": "",
            "list_schedules": "schedules:read",
            "create_schedule": "schedules:write",
        },
    )


class _Issuer:
    """The OAuth half of the document, without a verifier.

    ``protected_resource_metadata`` takes the credential source and asks it
    where to authenticate. A full verifier would work, but these tests are about
    document *shape*, and building a cache and a key to assert on a dict would
    obscure that.
    """

    def __init__(self) -> None:
        self._oauth = OAuthConfig(issuer=ISSUER, jwks_uri=JWKS_URI)

    def metadata(self) -> dict[str, object]:
        return {
            "authorization_servers": [self._oauth.issuer],
            "jwks_uri": self._oauth.jwks_uri,
        }


@pytest.fixture
def source() -> _Issuer:
    return _Issuer()


def test_document_names_the_authorization_server_not_itself(config, source) -> None:
    """A service listing itself as the authorization server sends its clients
    to the wrong host to get a token."""
    document = protected_resource_metadata(config, source)

    assert document is not None
    assert document["authorization_servers"] == [ISSUER]
    assert document["authorization_servers"] != [RESOURCE]


def test_document_carries_the_resource_identifier(config, source) -> None:
    document = protected_resource_metadata(config, source)
    assert document is not None
    assert document["resource"] == RESOURCE


def test_advertised_scopes_come_from_the_enforced_vocabulary(config, source) -> None:
    """The two lists must be the same object, or the document advertises a scope
    the server rejects and a client that trusted it gets an inexplicable 403."""
    document = protected_resource_metadata(config, source)

    assert document is not None
    assert document["scopes_supported"] == list(config.scopes_supported)
    assert set(document["scopes_supported"]) <= set(config.vocabulary)


def test_header_method_is_declared_explicitly(config, source) -> None:
    """Saying so stops a client probing the form-encoded variants RFC 6750 also
    permits but this transport does not."""
    document = protected_resource_metadata(config, source)

    assert document is not None
    assert document["bearer_methods_supported"] == ["header"]


def test_jwks_uri_is_published(config, source) -> None:
    document = protected_resource_metadata(config, source)

    assert document is not None
    assert document["jwks_uri"] == JWKS_URI


def test_service_name_is_published_when_declared() -> None:
    config = ServiceConfig(
        resource="https://calendar.example.com/mcp",
        service_name="calendar.example.com/mcp",
        scopes=["a:read"],
        tool_scopes={"r": "a:read"},
    )

    assert config.service_name == "calendar.example.com/mcp"


def test_metadata_url_is_absolute(config) -> None:
    """A client that followed a redirect has no base to resolve a relative URL
    against, so RFC 9728 §5.1 requires an absolute one."""
    url = protected_resource_metadata_url(config)

    assert url.startswith("https://")
    assert PRM_PATH in url
    # The resource's own path must follow the suffix, not precede it.
    assert url.index(PRM_PATH) < url.rindex("/mcp")


@pytest.mark.parametrize(
    ("resource", "expected"),
    [
        # No path component: the suffix alone.
        ("https://rs.example.com", "https://rs.example.com/.well-known/oauth-protected-resource"),
        # Path component: inserted *between host and path*, per §3.1. Appending
        # it would give .../mcp/.well-known/..., which resolves nowhere.
        (
            "https://rs.example.com/mcp",
            "https://rs.example.com/.well-known/oauth-protected-resource/mcp",
        ),
        (
            "https://rs.example.com/a/b",
            "https://rs.example.com/.well-known/oauth-protected-resource/a/b",
        ),
        # A query rides after the suffix, since §3.1 inserts before path *and* query.
        (
            "https://rs.example.com/mcp?tenant=1",
            "https://rs.example.com/.well-known/oauth-protected-resource/mcp?tenant=1",
        ),
    ],
)
def test_the_metadata_url_is_built_per_rfc9728(resource: str, expected: str) -> None:
    config = ServiceConfig(
        resource=resource, scopes=["notes:read"], tool_scopes={"t": "notes:read"}
    )

    assert protected_resource_metadata_url(config) == expected


def test_challenge_carries_the_metadata_url(config) -> None:
    challenge = resource_metadata_challenge(config)

    assert challenge.startswith("Bearer ")
    assert 'error="invalid_token"' in challenge
    assert f'resource_metadata="{protected_resource_metadata_url(config)}"' in challenge


def test_scope_challenge_names_the_missing_scope(config) -> None:
    """A client not told which scope to ask for retries the same scope and
    fails again."""
    challenge = scope_challenge(config, "schedules:write")

    assert 'error="insufficient_scope"' in challenge
    assert 'scope="schedules:write"' in challenge
    assert f'resource_metadata="{protected_resource_metadata_url(config)}"' in challenge


def test_challenge_escapes_a_quote_in_the_scope(config) -> None:
    """An unescaped quote would split the header and let a caller inject
    challenge parameters."""
    challenge = scope_challenge(config, 'we"ird')

    assert 'scope="we\\"ird"' in challenge


def test_description_is_escaped(config) -> None:
    challenge = resource_metadata_challenge(config, description='say "hi"')

    assert 'error_description="say \\"hi\\""' in challenge


def test_an_issuer_that_is_not_https_is_refused() -> None:
    """A resource server that trusts an http issuer accepts tokens anyone on the
    path minted."""
    with pytest.raises(ConfigurationError, match="not https"):
        OAuthConfig(issuer="http://auth.example.com")


def test_loopback_http_is_allowed_for_development() -> None:
    config = OAuthConfig(issuer="http://127.0.0.1:8000")

    assert config.issuer == "http://127.0.0.1:8000"


def test_the_jwks_uri_defaults_to_the_issuer_well_known_path() -> None:
    config = OAuthConfig(issuer=ISSUER)

    assert config.jwks_uri == ISSUER + "/.well-known/jwks.json"
    assert config.algorithms


def test_a_relative_resource_is_allowed() -> None:
    """Because behind a proxy it is the request's own Host, not this string."""
    service = ServiceConfig(scopes=["a:read"], tool_scopes={"r": "a:read"})
    assert service.resource == MCP_PATH
    assert JwtTokenVerifier(None, issuer=ISSUER, resource=service.resource)


def test_config_can_be_built_from_the_environment(
    monkeypatch: pytest.MonkeyPatch, config: ServiceConfig
) -> None:
    """The variable names are a deployment's contract and are read verbatim."""
    monkeypatch.setenv("SM_RESOURCE", RESOURCE)
    monkeypatch.setenv("SM_ISSUER", ISSUER)
    monkeypatch.setenv("SM_SERVICE_NAME", "calendar")

    service, oauth = from_env("SM", scopes=["a:read"], tool_scopes={"r": "a:read"})

    assert service.resource == RESOURCE
    assert service.service_name == "calendar"
    assert oauth.issuer == ISSUER


def test_missing_environment_variable_names_itself(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SM_RESOURCE", raising=False)
    monkeypatch.setenv("SM_ISSUER", ISSUER)

    with pytest.raises(ConfigurationError, match="SM_RESOURCE"):
        from_env("SM", scopes=["a:read"], tool_scopes={"r": "a:read"})


def test_oauth_settings_load_through_settings_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """The dataclass route keeps the same variable names as ``from_env``."""
    monkeypatch.setenv("SM_ISSUER", ISSUER)
    monkeypatch.setenv("SM_JWKS_URI", JWKS_URI)
    monkeypatch.setenv("SM_LEEWAY_SECONDS", "45")
    monkeypatch.setenv("SM_ALGORITHMS", "ES256 RS256")

    settings = oauth_settings_from_env("SM")

    assert settings == OAuthSettings(
        issuer=ISSUER, jwks_uri=JWKS_URI, leeway_seconds=45, algorithms="ES256 RS256"
    )


def test_validate_accepts_a_consistent_config(config: ServiceConfig) -> None:
    config.validate()


def test_validate_catches_a_tool_added_with_an_unknown_scope(config: ServiceConfig) -> None:
    config.policy._tool_scopes["sneaky"] = "not:in:vocabulary"

    with pytest.raises(ConfigurationError, match="outside the vocabulary"):
        config.validate()


def test_registering_a_tool_after_construction_is_validated(config: ServiceConfig) -> None:
    config.register("export", "schedules:read")

    assert config.require_scope_for("export") == "schedules:read"
    assert "schedules:read" in config.scopes_supported
