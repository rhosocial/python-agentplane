# src/rhosocial/agentplane/__init__.py

"""rhosocial-agentplane: the Service-MVC-App framework for Agent Data Plane.

The top-level namespace deliberately exports **track-neutral** objects only.
Sync/async classes are loaded lazily by name so that importing one track never
imports the other:

    from rhosocial.agentplane import Controller          # sync module only
    from rhosocial.agentplane import AsyncController     # async module only

For explicit, tree-shakeable imports use the submodules directly:
``rhosocial.agentplane.controller.sync`` / ``...async_``.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from .actions import (
    ActionId,
    ActionRef,
    ActionSpec,
    CliBinding,
    CredentialMode,
    Effect,
    McpBinding,
    McpResourceBinding,
    RestBinding,
    Track,
    WebBinding,
)
from .context import ActionContext, Outcome, outcome_from
from .core.build import BuildInfo, build_info
from .core.settings import (
    FileSettings,
    LayeredSettings,
    MappingSettings,
    SettingsProvider,
    settings_from_mapping,
)
from .core.storage.base import SchemaState, TablePrefix
from .errors import (
    AgentplaneError,
    ConfigurationError,
    DuplicateObject,
    ElicitationInvalidResponse,
    ElicitationUnavailable,
    ErrorFamily,
    JwkUnavailable,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    PrincipalNotResolved,
    RateLimited,
    ReauthenticationRequired,
    Refusal,
    RequestTimeout,
    ServiceUnavailable,
    StateConflict,
    StorageUnavailable,
    Unauthenticated,
    ValidationError,
)
from .features.base import AccessConfig, AuditConfig, AuditSink, LoggingConfig, TracingConfig
from .inputs import (
    FieldSpec,
    InputModel,
    SchemaProjection,
    SchemaProjectionError,
    mapping_input,
    parse_input,
    schema_type,
)
from .security.base import SELF_ISSUED, Principal, PrincipalKind, RateLimit, validate_scope
from .security.config import (
    HEALTH_PATH,
    MCP_PATH,
    PRM_PATH,
    OAuthConfig,
    OAuthSettings,
    ServiceConfig,
    from_values,
    oauth_settings_from_values,
)
from .security.credentials import CredentialSource, DiscoverySource
from .security.csrf.base import CsrfConfig
from .security.delegated.base import (
    DelegatedIssueInput,
    DelegatedLink,
    DelegatedPurposesInput,
    DelegatedStateInput,
    DelegatedWaitInput,
    Delegation,
    DelegationReasons,
    DelegationResult,
    ReasonCode,
    ReasonPolicy,
    UsageEntry,
)
from .security.identity import (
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
from .security.scopes import NO_SCOPE, ScopePolicy, ScopeSet
from .shell.web.base import Page
from .views import Bounded, Result, V, View, bounded, render_view, utcnow

__version__ = "1.0.0.dev1"

#: Track-specific names, loaded on first attribute access.
_LAZY: dict[str, tuple[str, str]] = {
    "Action": ("action.sync", "Action"),
    "AsyncAction": ("action.async_", "AsyncAction"),
    "Controller": ("controller.sync", "Controller"),
    "AsyncController": ("controller.async_", "AsyncController"),
    "Surface": ("surfaces.sync", "Surface"),
    "AsyncSurface": ("surfaces.async_", "AsyncSurface"),
    "rest_surface": ("surfaces.sync", "rest_surface"),
    "command_surface": ("surfaces.sync", "command_surface"),
    "webhook_surface": ("surfaces.sync", "webhook_surface"),
    "bare_surface": ("surfaces.sync", "bare_surface"),
    "arest_surface": ("surfaces.async_", "arest_surface"),
    "acommand_surface": ("surfaces.async_", "acommand_surface"),
    "abare_surface": ("surfaces.async_", "abare_surface"),
    "Application": ("application.sync", "Application"),
    "MountedAction": ("application.sync", "MountedAction"),
    "AsyncApplication": ("application.async_", "AsyncApplication"),
    "AsyncMountedAction": ("application.async_", "AsyncMountedAction"),
    "CliShell": ("shell.cli.sync", "CliShell"),
    "AsyncCliShell": ("shell.cli.async_", "AsyncCliShell"),
    "AsyncJwksCache": ("security.jwks", "AsyncJwksCache"),
    "JwksCache": ("security.jwks", "JwksCache"),
    "Jwk": ("security.jwks", "Jwk"),
    "JwkSet": ("security.jwks", "JwkSet"),
    "JwtTokenVerifier": ("security.verifier", "JwtTokenVerifier"),
    "resolve_for_sdk": ("security.verifier", "resolve_for_sdk"),
    "KeycloakConfig": ("security.keycloak", "KeycloakConfig"),
    "AsyncKeycloakResolver": ("security.keycloak", "AsyncKeycloakResolver"),
    "KeycloakTokenVerifier": ("shell.mcp.auth", "KeycloakTokenVerifier"),
    "build_mcp_app": ("shell.mcp.app", "build_mcp_app"),
    "build_asgi_app": ("shell.mcp.app", "build_asgi_app"),
    "auth_settings": ("shell.mcp.app", "auth_settings"),
    "BindSettings": ("shell.mcp.app", "BindSettings"),
    "DEFAULT_MAX_SESSIONS": ("shell.mcp.app", "DEFAULT_MAX_SESSIONS"),
    "DEFAULT_SESSION_IDLE_TIMEOUT": ("shell.mcp.app", "DEFAULT_SESSION_IDLE_TIMEOUT"),
    "ScopeEnforcement": ("shell.mcp.middleware", "ScopeEnforcement"),
    "PrincipalResolution": ("shell.mcp.middleware", "PrincipalResolution"),
    "ProtocolRevisionGate": ("shell.mcp.middleware", "ProtocolRevisionGate"),
    "ResourceEndpoints": ("shell.mcp.middleware", "ResourceEndpoints"),
    "PROTOCOL_REVISION": ("shell.mcp.middleware", "PROTOCOL_REVISION"),
    "BACKCHANNEL_PROTOCOL_VERSION": (
        "shell.mcp.middleware",
        "BACKCHANNEL_PROTOCOL_VERSION",
    ),
    "parse_bearer": ("shell.mcp.middleware", "parse_bearer"),
    "protected_resource_metadata": ("shell.mcp.metadata", "protected_resource_metadata"),
    "protected_resource_metadata_url": (
        "shell.mcp.metadata",
        "protected_resource_metadata_url",
    ),
    "resource_metadata_challenge": (
        "shell.mcp.metadata",
        "resource_metadata_challenge",
    ),
    "scope_challenge": ("shell.mcp.metadata", "scope_challenge"),
    "AccessFeature": ("features.sync", "AccessFeature"),
    "LoggingFeature": ("features.sync", "LoggingFeature"),
    "TracingFeature": ("features.sync", "TracingFeature"),
    "AuditFeature": ("features.sync", "AuditFeature"),
    "AsyncAccessFeature": ("features.async_", "AsyncAccessFeature"),
    "AsyncLoggingFeature": ("features.async_", "AsyncLoggingFeature"),
    "AsyncTracingFeature": ("features.async_", "AsyncTracingFeature"),
    "AsyncAuditFeature": ("features.async_", "AsyncAuditFeature"),
    "InMemoryUserDirectory": ("security.sync", "InMemoryUserDirectory"),
    "InMemoryRateLimiter": ("security.sync", "InMemoryRateLimiter"),
    "AsyncInMemoryUserDirectory": ("security.async_", "AsyncInMemoryUserDirectory"),
    "AsyncInMemoryRateLimiter": ("security.async_", "AsyncInMemoryRateLimiter"),
    "Container": ("core.container.sync", "Container"),
    "AsyncContainer": ("core.container.async_", "AsyncContainer"),
    "StorageModule": ("core.storage.sync", "StorageModule"),
    "NullStorage": ("core.storage.sync", "NullStorage"),
    "AsyncStorageModule": ("core.storage.async_", "AsyncStorageModule"),
    "AsyncNullStorage": ("core.storage.async_", "AsyncNullStorage"),
    "ConnectionSource": ("core.connection.sync", "ConnectionSource"),
    "AsyncConnectionSource": ("core.connection.async_", "AsyncConnectionSource"),
    "StorageLifecycle": ("core.lifecycle.sync", "StorageLifecycle"),
    "AsyncStorageLifecycle": ("core.lifecycle.async_", "AsyncStorageLifecycle"),
    "CsrfFeature": ("security.csrf.sync", "CsrfFeature"),
    "AsyncCsrfFeature": ("security.csrf.async_", "AsyncCsrfFeature"),
    "DelegatedPages": ("shell.web.pages.sync", "DelegatedPages"),
    "AsyncDelegatedPages": ("shell.web.pages.async_", "AsyncDelegatedPages"),
    "InMemoryDelegatedLinkStore": (
        "security.delegated.store.sync",
        "InMemoryDelegatedLinkStore",
    ),
    "AsyncInMemoryDelegatedLinkStore": (
        "security.delegated.store.async_",
        "AsyncInMemoryDelegatedLinkStore",
    ),
    "DelegatedLinkRestService": (
        "security.delegated.client.sync",
        "DelegatedLinkRestService",
    ),
    "AsyncDelegatedLinkRestService": (
        "security.delegated.client.async_",
        "AsyncDelegatedLinkRestService",
    ),
    "delegated_link_specs": ("security.delegated.actions.sync", "delegated_link_specs"),
    "async_delegated_link_specs": (
        "security.delegated.actions.async_",
        "async_delegated_link_specs",
    ),
    "async_delegated_mcp_specs": (
        "security.delegated.actions.async_",
        "async_delegated_mcp_specs",
    ),
    "SurfaceForwarder": ("application.sync", "SurfaceForwarder"),
    "AsyncSurfaceForwarder": ("application.async_", "AsyncSurfaceForwarder"),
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


# Neutral exports only: ``from rhosocial.agentplane import *`` must not load
# either track. Track classes are available by explicit name.
__all__ = [
    "ActionId",
    "ActionRef",
    "ActionSpec",
    "CliBinding",
    "CredentialMode",
    "Effect",
    "McpBinding",
    "McpResourceBinding",
    "RestBinding",
    "Track",
    "WebBinding",
    "ActionContext",
    "Outcome",
    "outcome_from",
    "BuildInfo",
    "build_info",
    "FileSettings",
    "LayeredSettings",
    "MappingSettings",
    "SettingsProvider",
    "settings_from_mapping",
    "SchemaState",
    "TablePrefix",
    "AgentplaneError",
    "ConfigurationError",
    "DuplicateObject",
    "ElicitationInvalidResponse",
    "ElicitationUnavailable",
    "ErrorFamily",
    "JwkUnavailable",
    "NotFound",
    "PayloadTooLarge",
    "PermissionDenied",
    "PrincipalNotResolved",
    "ReauthenticationRequired",
    "RateLimited",
    "RequestTimeout",
    "Refusal",
    "ServiceUnavailable",
    "StateConflict",
    "StorageUnavailable",
    "Unauthenticated",
    "ValidationError",
    "InputModel",
    "FieldSpec",
    "mapping_input",
    "parse_input",
    "schema_type",
    "SchemaProjection",
    "SchemaProjectionError",
    "AccessConfig",
    "AuditConfig",
    "AuditSink",
    "LoggingConfig",
    "TracingConfig",
    "CsrfConfig",
    "DelegatedIssueInput",
    "DelegatedLink",
    "DelegatedPurposesInput",
    "DelegatedStateInput",
    "DelegatedWaitInput",
    "Delegation",
    "DelegationReasons",
    "DelegationResult",
    "ReasonCode",
    "ReasonPolicy",
    "UsageEntry",
    "Page",
    "Principal",
    "PrincipalKind",
    "SELF_ISSUED",
    "RateLimit",
    "validate_scope",
    "CredentialSource",
    "DiscoverySource",
    "ScopeSet",
    "ScopePolicy",
    "NO_SCOPE",
    "ServiceConfig",
    "OAuthConfig",
    "OAuthSettings",
    "from_values",
    "oauth_settings_from_values",
    "PRM_PATH",
    "MCP_PATH",
    "HEALTH_PATH",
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
    "Bounded",
    "Result",
    "V",
    "View",
    "bounded",
    "render_view",
    "utcnow",
    "__version__",
]
