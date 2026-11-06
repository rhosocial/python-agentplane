# src/rhosocial/agentplane/security/scopes.py

"""Scope enforcement at the edge.

One guard answers everywhere: :func:`has_scope` for programmatic/adapter use,
:func:`requires_scope` as the FastAPI decorator for in-place route
registration. Both consult the resolved :class:`~.AccessContext` only --
authority flows from the provider's answer, never from raw headers (v0
frozen-surface).
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, TypeVar

from ..core.errors import PermissionDenied, Unauthenticated
from .identity import AccessContext, validate_scope

_AnyFunc = TypeVar("_AnyFunc", bound=Callable[..., Any])


def has_scope(
    context: AccessContext | None,
    scope: str,
) -> AccessContext:
    """Return the context if it carries ``scope``, raise otherwise.

    ``None`` as context means "nothing resolved yet" -- unauthorized, not
    forbidden: the caller never presented a usable identity. Non-HTTP shells
    (CLI, MCP in A2) call this directly after resolving their own token.
    """
    validate_scope(scope)
    if context is None:
        raise Unauthenticated("no identity resolved for this operation")
    if not context.may(scope):
        raise PermissionDenied(
            f"subject {context.subject!r} lacks required scope {scope!r}",
            details={"subject": context.subject, "scope": scope},
        )
    return context


def requires_scope(scope: str) -> Callable[[_AnyFunc], _AnyFunc]:
    """FastAPI decorator: enforce ``scope`` on an async route handler.

    Reads the context the identity middleware parked on ``request.state``.
    Decorator-time :func:`validate_scope` keeps a malformed scope from ever
    shipping inside a route table.
    """
    validate_scope(scope)

    def decorator(fn: _AnyFunc) -> _AnyFunc:
        import functools
        import inspect

        if not inspect.iscoroutinefunction(fn):
            raise TypeError("requires_scope decorates async route handlers only")

        async def wrapper(*args: Any, **kwargs: Any) -> Any:
            from fastapi import Request

            request: Request | None = None
            for candidate in args:
                if isinstance(candidate, Request):
                    request = candidate
                    break
            if request is None:
                candidate = kwargs.get("request")
                if isinstance(candidate, Request):
                    request = candidate
            context = getattr(request.state, "access_context", None) if request else None
            has_scope(context, scope)
            return await fn(*args, **kwargs)

        functools.wraps(fn)(wrapper)
        # FastAPI builds handler dependencies from the signature: keep fn's.
        wrapper.__signature__ = inspect.signature(fn)  # type: ignore[attr-defined]
        return wrapper  # type: ignore[return-value]

    return decorator
