# src/rhosocial/agentplane/security/identity.py

"""Who is calling, and the one place that question is answered.

``current_principal()`` is the only supported way to read the caller's
identity. Not a convention — a rule with a cost: a function that takes a
``principal_id`` argument is a function whose caller can choose the answer, and
every such function is one forgotten ``await`` away from leaking a row.

The value comes from two places, and they are read in this order:

1. **The request's ContextVar**, bound by the shell that authenticated the
   credential — the MCP middleware, the REST adapter, the web session.
2. **A ContextVar a CLI process binds once at startup.** The CLI has no HTTP
   request and therefore no shell authentication layer, so it binds the
   credential it was given directly.

Both paths carry an already-verified value for the duration of one call, not a
session: nothing here is readable after the request that set it, so a
revocation takes effect on the next request exactly as it would have without
any caching at all.

**Projection.** A service that keeps a local row per central user (a *projection*)
resolves it once per request and publishes the local integer id on a third
ContextVar. The resolver is injected — ``register_projection_resolver`` — so
this module carries no persistence and no ORM dependency; a service with no
projection table simply never registers one, and ``resolve_projection=False``
on the MCP shell skips the lookup entirely.

This module imports no model and no database.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextvars import ContextVar, Token

from ..errors import ConfigurationError, PrincipalNotResolved, Unauthenticated
from .base import SELF_ISSUED, Principal

__all__ = [
    "Principal",
    "SELF_ISSUED",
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
]

#: The request binding. Named for the framework rather than for a transport so
#: that a REST request, an MCP call and a CLI invocation read the same value.
_principal: ContextVar[Principal | None] = ContextVar(
    "rhosocial_agentplane_principal", default=None
)

#: The CLI's binding. Separate from ``_principal`` so that a CLI process can
#: never overwrite — or be overwritten by — a value set on the request path.
_cli_principal: ContextVar[Principal | None] = ContextVar(
    "rhosocial_agentplane_cli_principal", default=None
)

#: The resolved local id for the current request, or ``None``.
#:
#: A per-request memo, not a cache: it is never read across requests, so
#: revocation and suspension semantics are unchanged. It exists because every
#: ownership predicate needs the same integer, and without it a request
#: touching five tables would resolve it five times.
_principal_id: ContextVar[int | None] = ContextVar(
    "rhosocial_agentplane_principal_id", default=None
)

#: Async callable ``(Principal) -> int``: find-or-create the projection row.
#: A one-slot holder rather than a module-level name, because rebinding a
#: module global needs ``global`` and the fact being tracked here ("which
#: resolver is *this* process's projection") deserves one visible place.
_projection_resolver: list[Callable[[Principal], Awaitable[int]]] = []


def current_principal() -> Principal:
    """The verified caller, or raise :class:`Unauthenticated`.

    Fails closed with no fallback. A caller that catches ``Unauthenticated``
    and proceeds anyway has removed the only barrier this design has.
    """
    principal = _principal.get() or _cli_principal.get()
    if principal is None:
        raise Unauthenticated(
            "no verified identity in this context. On a remote request the "
            "credential must have been accepted before any handler runs; in "
            "the CLI, bind one with set_cli_principal()."
        )
    return principal


def current_central_user_id() -> str:
    """The caller's ``sub`` — cheap, no lookup."""
    return current_principal().central_user_id


def set_current_principal(principal: Principal) -> Token[Principal | None]:
    """Bind *principal* for the current request. Returns a reset token.

    For the request path this is called from a shell; for tests and for
    embedding, it is the supported way to act as a given identity without
    minting a credential.
    """
    return _principal.set(principal)


def reset_current_principal(token: Token[Principal | None]) -> None:
    """Undo :func:`set_current_principal`."""
    _principal.reset(token)


def set_cli_principal(principal: Principal) -> Token[Principal | None]:
    """Bind the identity a CLI process runs as.

    The CLI is authorised by local access: whoever can run the process already
    holds the credentials. This binds *which* identity that is, and the value
    still came from a real credential — the CLI verifies it through the same
    verifier a request would.
    """
    return _cli_principal.set(principal)


def reset_cli_principal(token: Token[Principal | None]) -> None:
    """Undo :func:`set_cli_principal`."""
    _cli_principal.reset(token)


def register_projection_resolver(
    resolver: Callable[[Principal], Awaitable[int]],
) -> Callable[[Principal], Awaitable[int]]:
    """Declare the process's projection resolver. Returns it.

    Idempotent for the same callable and an error for a different one: a
    process serves exactly one service, so a second projection is either a test
    artefact or a bug, and letting the last registration win would mean two
    tallies keyed by whichever was registered last.
    """
    if _projection_resolver and _projection_resolver[0] is not resolver:
        raise ConfigurationError(
            "a projection resolver is already registered for this process; "
            "refusing to replace it. Tests that need a clean slate must reset "
            "the registration explicitly."
        )
    if not _projection_resolver:
        _projection_resolver.append(resolver)
    return resolver


def registered_projection_resolver() -> Callable[[Principal], Awaitable[int]]:
    """The registered resolver, or a named error.

    Named because the fix is one line at the service's import site, while an
    anonymous ``NoneType is not callable`` at the first request sends the reader
    to the wrong file entirely.
    """
    if not _projection_resolver:
        raise ConfigurationError(
            "no projection resolver is registered. Call "
            "register_projection_resolver() once at import time — without it "
            "the ownership predicate has nothing to resolve against. A service "
            "with no projection table passes resolve_projection=False instead."
        )
    return _projection_resolver[0]


def current_principal_id() -> int:
    """The caller's local projection id, from the request's memo.

    Synchronous, and necessarily so: both enforcement points run in a model's
    ``__init__`` or save hook, neither of which can await. Resolving the
    projection may have to create a row, so that happens once per request in
    the shell's ``PrincipalResolution`` layer, and this only reads the result.

    :raises Unauthenticated: no verified identity in this context.
    :raises PrincipalNotResolved: an identity exists but its projection has not
        been resolved yet. Distinct from the above because collapsing them
        produces a 401 that sends an operator to inspect a token that is
        perfectly fine.
    """
    memo = _principal_id.get()
    if memo is not None:
        return memo
    # Calling this raises `Unauthenticated` when nobody is calling at all, and
    # falls through to the specific error when somebody is but nothing has
    # resolved them yet.
    current_principal()
    raise PrincipalNotResolved(
        "a verified identity is present but its projection has not been "
        "resolved. The shell's PrincipalResolution layer must run before any "
        "handler constructs an ownership predicate — or call "
        "ensure_principal_id() yourself."
    )


async def ensure_principal_id(principal: Principal | None = None) -> int:
    """Resolve the projection for *principal* (default: the caller), memoised.

    The memo is only written when the resolved principal **is** the current
    one. That distinction is the reason this and the resolver are separate: a
    management command asking "what is the id for user X" must not overwrite the
    memo, or the next ``current_principal_id()`` in the same request would
    answer with the wrong user.
    """
    if principal is None:
        memo = _principal_id.get()
        if memo is not None:
            return memo
        caller = current_principal()
    else:
        caller = principal
    resolved = int(await registered_projection_resolver()(caller))
    if principal is None or principal == _current_principal_or_none():
        _principal_id.set(resolved)
    return resolved


def publish_principal_id(principal_id: int) -> Token[int | None]:
    """Bind an already-resolved id for the rest of the request."""
    return _principal_id.set(principal_id)


def clear_principal_id(token: Token[int | None]) -> None:
    """Undo :func:`publish_principal_id`."""
    _principal_id.reset(token)


def _current_principal_or_none() -> Principal | None:
    try:
        return current_principal()
    except Unauthenticated:
        return None
