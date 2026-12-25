# src/rhosocial/agentplane/security/identity/__init__.py
"""Identity: the provider interface and its two deployment suites."""

from __future__ import annotations

from .provider import (
    ConsoleIdentityProvider,
    IdentityKey,
    IdentityProvider,
    LocalIdentityProvider,
    identity_key,
)

__all__ = [
    "ConsoleIdentityProvider",
    "IdentityKey",
    "IdentityProvider",
    "LocalIdentityProvider",
    "identity_key",
]
