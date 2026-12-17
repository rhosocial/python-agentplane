# src/rhosocial/agentplane/deploy/security.py

"""Environment -> security configuration, for deployment entry points.

The core builds configurations from values (:func:`~rhosocial.agentplane.
security.config.from_values`); these wrappers are the environment adapter, and
they live with the rest of the environment reads.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ..security.config import (
    OAuthConfig,
    OAuthSettings,
    ServiceConfig,
    from_values,
    oauth_settings_from_values,
)
from .settings import EnvironmentSettings

__all__ = ["from_env", "oauth_settings_from_env"]


def from_env(
    prefix: str,
    *,
    scopes: Any,
    tool_scopes: Mapping[str, str],
    resource: str | None = None,
    issuer: str | None = None,
    jwks_uri: str | None = None,
    service_name: str | None = None,
) -> tuple[ServiceConfig, OAuthConfig]:
    """Build both configurations from ``<PREFIX>_*`` environment variables."""
    return from_values(
        prefix,
        EnvironmentSettings().values(),
        scopes=scopes,
        tool_scopes=tool_scopes,
        resource=resource,
        issuer=issuer,
        jwks_uri=jwks_uri,
        service_name=service_name,
    )


def oauth_settings_from_env(prefix: str) -> OAuthSettings:
    """Load :class:`OAuthSettings` from ``<PREFIX>_*`` environment variables."""
    return oauth_settings_from_values(prefix, EnvironmentSettings().values())
