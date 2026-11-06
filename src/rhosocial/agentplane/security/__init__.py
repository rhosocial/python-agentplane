# src/rhosocial/agentplane/security/__init__.py

"""The authentication/authorization core, shared by all four shells.

Identity resolves once per request into an :class:`~.AccessContext`; scope
checks answer from it; delegated action links are issued and redeemed
independently of protocol. v0 ships the fixed-token provider proven by the
tracker plus the link machinery; KeycloakIdentity arrives in A2 on the same
IdentityProvider interface, touching no shell.
"""

from .identity import (
    DEV_MODE_SUBJECT,
    DEV_SCOPES,
    AccessContext,
    FixedTokenIdentity,
    IdentityProvider,
    validate_scope,
)
from .links import (
    InMemoryRedeemStore,
    LinkAlreadyRedeemed,
    LinkClaims,
    LinkExpired,
    LinkInvalid,
    LinkSigner,
    RedeemStore,
    SignedLink,
)
from .scopes import has_scope, requires_scope

__all__ = [
    "AccessContext",
    "DEV_MODE_SUBJECT",
    "DEV_SCOPES",
    "FixedTokenIdentity",
    "IdentityProvider",
    "InMemoryRedeemStore",
    "LinkAlreadyRedeemed",
    "LinkClaims",
    "LinkExpired",
    "LinkInvalid",
    "LinkSigner",
    "RedeemStore",
    "SignedLink",
    "has_scope",
    "requires_scope",
    "validate_scope",
]
