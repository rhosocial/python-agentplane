# tests/unit/test_access_feature.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import (
    AccessConfig,
    ActionContext,
    ActionSpec,
    PermissionDenied,
    Principal,
    RateLimit,
    RateLimited,
    Unauthenticated,
)
from rhosocial.agentplane.features.async_.access import check_access as check_access_async
from rhosocial.agentplane.features.sync.access import check_access
from rhosocial.agentplane.security.async_ import (
    AsyncInMemoryRateLimiter,
    AsyncInMemoryUserDirectory,
)
from rhosocial.agentplane.security.sync import InMemoryRateLimiter, InMemoryUserDirectory

READ = "runs.runs:read"
USERS = {
    "alice-read": Principal("alice", frozenset({READ})),
    "eve-none": Principal("eve", frozenset()),
}


class _Action:
    def run(self, ctx):
        return None


def _spec(*, credential: str = "required", scopes=frozenset({READ})) -> ActionSpec:
    return ActionSpec(
        id="x",
        action=_Action(),
        track="sync",
        credential=credential,
        scopes=scopes,
    )


def test_access_resolves_identity_and_clears_credential() -> None:
    ctx = ActionContext(action=_spec(), credential="alice-read")
    check_access(AccessConfig(resolver=InMemoryUserDirectory(USERS)), ctx)
    assert ctx.identity is not None
    assert ctx.identity.subject == "alice"
    assert ctx.credential is None


def test_access_rejects_missing_and_invalid_credential() -> None:
    ctx = ActionContext(action=_spec(), credential=None)
    with pytest.raises(Unauthenticated):
        check_access(AccessConfig(resolver=InMemoryUserDirectory(USERS)), ctx)
    assert ctx.credential is None

    ctx = ActionContext(action=_spec(), credential="nope")
    with pytest.raises(Unauthenticated):
        check_access(AccessConfig(resolver=InMemoryUserDirectory(USERS)), ctx)
    assert ctx.credential is None


def test_access_enforces_scopes() -> None:
    ctx = ActionContext(action=_spec(), credential="eve-none")
    with pytest.raises(PermissionDenied):
        check_access(AccessConfig(resolver=InMemoryUserDirectory(USERS)), ctx)


def test_access_rate_limit() -> None:
    config = AccessConfig(
        resolver=InMemoryUserDirectory(USERS),
        limiter=InMemoryRateLimiter(),
        default_rate=RateLimit(1, 60.0),
    )
    check_access(config, ActionContext(action=_spec(), credential="alice-read"))
    with pytest.raises(RateLimited):
        check_access(config, ActionContext(action=_spec(), credential="alice-read"))


async def test_async_access_matches_sync_semantics() -> None:
    config = AccessConfig(
        resolver=AsyncInMemoryUserDirectory(USERS),
        limiter=AsyncInMemoryRateLimiter(),
        default_rate=RateLimit(1, 60.0),
    )
    ctx = ActionContext(action=_spec(), credential="alice-read")
    await check_access_async(config, ctx)
    assert ctx.identity is not None
    assert ctx.identity.subject == "alice"
    assert ctx.credential is None

    with pytest.raises(RateLimited):
        await check_access_async(config, ActionContext(action=_spec(), credential="alice-read"))


def test_anonymous_principal_is_used_without_a_credential() -> None:
    dev = Principal("dev", frozenset({READ}))
    ctx = ActionContext(action=_spec(), credential=None)
    check_access(AccessConfig(anonymous_principal=dev), ctx)
    assert ctx.identity == dev


def test_anonymous_principal_is_not_a_substitute_for_a_bad_credential() -> None:
    dev = Principal("dev", frozenset({READ}))
    ctx = ActionContext(action=_spec(), credential="nope")
    with pytest.raises(Unauthenticated):
        check_access(AccessConfig(anonymous_principal=dev), ctx)


def test_anonymous_principal_still_needs_the_scope() -> None:
    dev = Principal("dev", frozenset())
    with pytest.raises(PermissionDenied):
        check_access(
            AccessConfig(anonymous_principal=dev),
            ActionContext(action=_spec(), credential=None),
        )


async def test_async_anonymous_principal_matches() -> None:
    dev = Principal("dev", frozenset({READ}))
    ctx = ActionContext(action=_spec(), credential=None)
    await check_access_async(AccessConfig(anonymous_principal=dev), ctx)
    assert ctx.identity == dev
