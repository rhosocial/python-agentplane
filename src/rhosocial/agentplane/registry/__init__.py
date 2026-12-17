# src/rhosocial/agentplane/registry/__init__.py

"""The application registry: what a domain application publishes about itself.

The management plane reads an ``AppManifest`` from ``/.well-known/agent-app.json``
(see ``docs/domain-app-spec.md``); the value objects here are the contract.
"""

from __future__ import annotations

from .manifest import (
    SCHEMA_VERSION,
    AppManifest,
    FeedDescriptor,
    ManifestError,
    OwnerDescriptor,
    PermissionDescriptor,
    WidgetDescriptor,
)
from .version import AppVersion, ManifestVersionError

__all__ = [
    "SCHEMA_VERSION",
    "AppManifest",
    "AppVersion",
    "FeedDescriptor",
    "ManifestError",
    "ManifestVersionError",
    "OwnerDescriptor",
    "PermissionDescriptor",
    "WidgetDescriptor",
]
