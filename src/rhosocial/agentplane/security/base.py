# src/rhosocial/agentplane/security/base.py

"""Track-neutral security value objects and pure validators.

Nothing here performs I/O, awaits, or reaches a protocol. The sync and async
resolver/limiter implementations live in their own modules and never import
each other.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from ..errors import ValidationError

_SCOPE_RE = re.compile(r"^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*:[a-z][a-z0-9_]*$")
_UNITS = {"second": 1.0, "minute": 60.0, "hour": 3600.0}


def validate_scope(scope: str) -> str:
    """Assert the ``<service>.<resource>:<action>`` shape and echo it back."""
    if not _SCOPE_RE.match(scope):
        raise ValidationError(
            f"scope {scope!r} does not match <service>.<resource>:<action>",
            details={"scope": scope, "pattern": _SCOPE_RE.pattern},
        )
    return scope


@dataclass(frozen=True)
class RateLimit:
    """A fixed-window allowance, e.g. ``2/second``."""

    limit: int
    window_seconds: float

    @classmethod
    def parse(cls, spec: str) -> RateLimit:
        try:
            count, period = spec.split("/", 1)
            limit = int(count)
            if period in _UNITS:
                window = _UNITS[period]
            elif period.endswith("s"):
                window = float(period[:-1])
            else:
                raise ValueError(period)
        except (ValueError, KeyError) as exc:
            raise ValidationError(f"invalid rate spec: {spec!r}") from exc
        if limit <= 0 or window <= 0:
            raise ValidationError(f"rate spec must be positive: {spec!r}")
        return cls(limit=limit, window_seconds=window)


def _empty_claims() -> Mapping[str, Any]:
    return MappingProxyType({})


@dataclass(frozen=True)
class Principal:
    """Authenticated principal: the single source of scopes and claims."""

    subject: str
    scopes: frozenset[str] = frozenset()
    claims: Mapping[str, Any] = field(default_factory=_empty_claims)
    rate: RateLimit | None = None

    def has_scope(self, scope: str) -> bool:
        return scope in self.scopes
