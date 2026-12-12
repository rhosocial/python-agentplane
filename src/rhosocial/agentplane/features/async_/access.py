# src/rhosocial/agentplane/features/async_/access.py

"""Async access Feature: validity -> scope -> rate, in one place."""

from __future__ import annotations

import logging
from typing import Any

from ...context import ActionContext, Outcome
from ...errors import PermissionDenied, RateLimited, Unauthenticated
from ...security.base import RateLimit
from ..base import AccessConfig

logger = logging.getLogger("rhosocial.agentplane")


class AsyncAccessFeature:
    """Async access feature. The endpoint's ActionSpec supplies scopes."""

    def __init__(self, config: AccessConfig | None = None) -> None:
        self.config = config or AccessConfig()

    async def wrap(self, action: Any, ctx: ActionContext) -> Any:
        await check_access(self.config, ctx)
        return await action(ctx)

    async def observe(self, ctx: ActionContext, outcome: Outcome) -> None:
        return None


async def check_access(config: AccessConfig, ctx: ActionContext) -> None:
    spec = ctx.action
    if spec is None:
        raise RuntimeError("access check requires ctx.action to be bound")

    client_key = str(ctx.transport.get("client_key", "anonymous"))
    try:
        if config.rate_before_identity and config.limiter is not None:
            await _check_rate(config, ctx, key=client_key, limit=config.default_rate)

        if spec.credential != "none" and ctx.identity is None:
            if config.credential == "hmac":
                principal = await _verify_hmac(config, ctx)
                if principal is None:
                    raise Unauthenticated("invalid callback signature")
                ctx.identity = principal
            elif ctx.credential:
                resolver = config.resolver
                if resolver is None:
                    raise Unauthenticated("no resolver configured")
                principal = await resolver.resolve(ctx.credential)
                if principal is None:
                    raise Unauthenticated("invalid credential")
                ctx.identity = principal
            elif config.anonymous_principal is not None:
                logger.warning(
                    "no credential presented; acting as the configured anonymous "
                    "principal %r (development mode)",
                    config.anonymous_principal.subject,
                )
                ctx.identity = config.anonymous_principal
            elif spec.credential == "required":
                raise Unauthenticated("missing credential")

        if spec.scopes:
            if ctx.identity is None:
                raise PermissionDenied(f"missing scope: {sorted(spec.scopes)[0]}")
            for scope in spec.scopes:
                ctx.require_scope(scope)

        if not config.rate_before_identity:
            limit = (
                ctx.identity.rate
                if ctx.identity is not None and ctx.identity.rate is not None
                else config.default_rate
            )
            key = ctx.identity.subject if ctx.identity else client_key
            await _check_rate(config, ctx, key=key, limit=limit)
    finally:
        ctx.credential = None


async def _verify_hmac(config: AccessConfig, ctx: ActionContext) -> Any:
    verifier = config.hmac_verifier
    if verifier is None:
        return None
    http = ctx.transport.get("http", {})
    headers = http.get("headers", {})
    return await verifier.verify(
        payload=http.get("raw_body", b""),
        signature=headers.get("x-hub-signature-256", ""),
        headers=headers,
    )


async def _check_rate(
    config: AccessConfig,
    ctx: ActionContext,
    *,
    key: str,
    limit: RateLimit | None,
) -> None:
    if config.limiter is None or limit is None:
        return
    if not await config.limiter.allow(key, limit):
        raise RateLimited(
            f"rate limit exceeded for {key}",
            details={"key": key},
            retry_after=limit.window_seconds,
        )
