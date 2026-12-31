# src/rhosocial/agentplane/security/__init__.py

"""The identity seam shared by all four shells.

Everything imported eagerly here is protocol-free and needs no third-party
package: the principal, the credential-source protocol, the scope vocabulary
and the service configuration. The parts that need ``pyjwt``/``httpx`` (the
JWKS cache) or the ``mcp`` SDK (the token verifier and its SDK adapter) are
resolved on first attribute access, so importing this package stays possible in
a deployment that installed only the core dependencies:

    from rhosocial.agentplane.security import Principal, CredentialSource
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .base import SELF_ISSUED, Principal, PrincipalKind, RateLimit, validate_scope
from .config import (
    HEALTH_PATH,
    MCP_PATH,
    PRM_PATH,
    OAuthConfig,
    OAuthSettings,
    ServiceConfig,
    from_values,
    oauth_settings_from_values,
)
from .credentials import CredentialSource, DiscoverySource
from .identity import (
    clear_principal_id,
    current_central_user_id,
    current_principal,
    current_principal_id,
    ensure_principal_id,
    publish_principal_id,
    register_projection_resolver,
    registered_projection_resolver,
    reset_cli_principal,
    reset_current_principal,
    set_cli_principal,
    set_current_principal,
)
from .scopes import NO_SCOPE, ScopePolicy, ScopeSet

__all__ = [
    # value objects
    "Principal",
    "PrincipalKind",
    "SELF_ISSUED",
    "RateLimit",
    "validate_scope",
    # identity
    "current_principal",
    "current_central_user_id",
    "current_principal_id",
    "set_current_principal",
    "reset_current_principal",
    "set_cli_principal",
    "reset_cli_principal",
    "publish_principal_id",
    "clear_principal_id",
    "ensure_principal_id",
    "register_projection_resolver",
    "registered_projection_resolver",
    # credentials
    "CredentialSource",
    "DiscoverySource",
    # authorization
    "ScopeSet",
    "ScopePolicy",
    "NO_SCOPE",
    # configuration
    "ServiceConfig",
    "OAuthConfig",
    "OAuthSettings",
    "from_values",
    "oauth_settings_from_values",
    "PRM_PATH",
    "MCP_PATH",
    "HEALTH_PATH",
    # JWKS cache ([mcp] extra: pyjwt + httpx)
    "Jwk",
    "JwkSet",
    "JwksCache",
    "AsyncJwksCache",
    "SUPPORTED_ALGORITHMS",
    "DEFAULT_ALGORITHMS",
    # token verification ([mcp] extra: mcp + pyjwt)
    "JwtTokenVerifier",
    "resolve_for_sdk",
    "publish_verified",
    "take_verified",
    "clear_verified",
    # Keycloak resolver ([mcp] extra)
    "KeycloakConfig",
    "AsyncKeycloakResolver",
]

#: Names that pull in the ``[mcp]`` extra, resolved on first access.
_LAZY: dict[str, tuple[str, str]] = {
    "Jwk": ("jwks", "Jwk"),
    "JwkSet": ("jwks", "JwkSet"),
    "JwksCache": ("jwks", "JwksCache"),
    "AsyncJwksCache": ("jwks", "AsyncJwksCache"),
    "SUPPORTED_ALGORITHMS": ("jwks", "SUPPORTED_ALGORITHMS"),
    "DEFAULT_ALGORITHMS": ("jwks", "DEFAULT_ALGORITHMS"),
    "JwtTokenVerifier": ("verifier", "JwtTokenVerifier"),
    "resolve_for_sdk": ("verifier", "resolve_for_sdk"),
    "publish_verified": ("verifier", "publish_verified"),
    "take_verified": ("verifier", "take_verified"),
    "clear_verified": ("verifier", "clear_verified"),
    "KeycloakConfig": ("keycloak", "KeycloakConfig"),
    "AsyncKeycloakResolver": ("keycloak", "AsyncKeycloakResolver"),
}


def __getattr__(name: str) -> Any:
    target = _LAZY.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    module = import_module(f".{module_name}", __name__)
    value = getattr(module, attr_name)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *_LAZY})
