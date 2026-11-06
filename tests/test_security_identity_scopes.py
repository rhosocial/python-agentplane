# tests/test_security_identity_scopes.py
"""Identity resolution and scope enforcement, the four-shell shared core."""

from __future__ import annotations

import asyncio

import pytest

from rhosocial.agentplane.core.errors import (
    PermissionDenied,
    Unauthenticated,
    ValidationError,
)
from rhosocial.agentplane.security.identity import (
    DEV_MODE_SUBJECT,
    DEV_SCOPES,
    AccessContext,
    FixedTokenIdentity,
    validate_scope,
)
from rhosocial.agentplane.security.scopes import has_scope, requires_scope


def _strict() -> FixedTokenIdentity:
    return FixedTokenIdentity("s3cret", scopes=frozenset({"demo.hi:read", "demo.hi:write"}))


def test_validate_scope_shapes() -> None:
    assert validate_scope("user.users:read") == "user.users:read"
    assert validate_scope("a.b:write_2") == "a.b:write_2"
    for bad in ("users:read", "User.users:read", "a.b.c:read", "a.b:", "", "a.B:read"):
        with pytest.raises(ValidationError):
            validate_scope(bad)


def test_strict_provider_resolution() -> None:
    provider = _strict()
    assert provider.dev_mode is False
    ctx = asyncio.run(provider.resolve("s3cret"))
    assert ctx.scopes == frozenset({"demo.hi:read", "demo.hi:write"})
    assert ctx.method == "fixed_token"

    with pytest.raises(Unauthenticated):
        asyncio.run(provider.resolve(None))
    with pytest.raises(Unauthenticated):
        asyncio.run(provider.resolve("wrong"))
    with pytest.raises(Unauthenticated):
        asyncio.run(provider.resolve(""))


def test_empty_configured_token_is_dev_mode() -> None:
    provider = FixedTokenIdentity("", scopes=frozenset({"demo.hi:read"}))
    assert provider.dev_mode is True
    for token in (None, "anything", ""):
        ctx = asyncio.run(provider.resolve(token))
        assert ctx.subject == DEV_MODE_SUBJECT
        assert ctx.scopes == DEV_SCOPES
        assert ctx.method == "dev_mode"


def test_access_context_wildcard() -> None:
    wide = AccessContext(subject="op", scopes=DEV_SCOPES)
    assert wide.may("anything.at.all:manage") is True
    narrow = AccessContext(subject="op", scopes=frozenset({"a.b:read"}))
    assert narrow.may("a.b:read") and not narrow.may("a.b:write")


def test_has_scope_raises_the_right_error() -> None:
    ctx = asyncio.run(_strict().resolve("s3cret"))
    assert has_scope(ctx, "demo.hi:read") is ctx
    with pytest.raises(Unauthenticated):
        has_scope(None, "demo.hi:read")
    with pytest.raises(PermissionDenied):
        has_scope(ctx, "demo.admin:write")


def test_requires_scope_rejects_sync_handlers() -> None:
    def sync_handler() -> None:
        return None

    decorator = requires_scope("demo.hi:read")
    with pytest.raises(TypeError):
        decorator(sync_handler)  # type: ignore[arg-type]
