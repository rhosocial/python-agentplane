# src/rhosocial/agentplane/views.py

"""Protocol-neutral result envelope (the V layer).

V is plain data: no HTTP types, no rendering, no serialization. Each shell
renders the envelope into its own protocol response through ``render_view``.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, is_dataclass
from datetime import datetime, timezone
from typing import Any, Generic, Protocol, TypeVar, runtime_checkable

T = TypeVar("T")

#: Backward-compatible alias for "some protocol-neutral return value".
V = Any


@runtime_checkable
class View(Protocol):
    """Anything that can render itself into a plain mapping."""

    def as_dict(self) -> dict[str, Any]: ...


@dataclass(frozen=True)
class Bounded(Generic[T]):
    """A bounded result: data plus retrieval metadata, no protocol types."""

    data: list[T]
    total: int | None = None
    cursor: str | None = None
    next: str | None = None  # noqa: A003 - wire field name, fixed by contract
    has_more: bool = False
    truncated: bool = False
    freshness: datetime | None = None
    hint: str | None = None
    untrusted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": list(self.data),
            "total": self.total,
            "cursor": self.cursor,
            "next": self.next,
            "has_more": self.has_more,
            "truncated": self.truncated,
            "freshness": self.freshness.isoformat() if self.freshness else None,
            "hint": self.hint,
            "untrusted": self.untrusted,
        }


@dataclass(frozen=True)
class Result(Generic[T]):
    """A single-valued result with optional retrieval metadata."""

    data: T
    meta: dict[str, Any] | None = None
    hint: str | None = None
    untrusted: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "data": self.data,
            "meta": dict(self.meta) if self.meta else {},
            "hint": self.hint,
            "untrusted": self.untrusted,
        }


def bounded(
    data: list[T],
    *,
    total: int | None = None,
    cursor: str | None = None,
    next_token: str | None = None,
    has_more: bool = False,
    truncated: bool = False,
    freshness: datetime | None = None,
    hint: str | None = None,
    untrusted: bool = False,
) -> Bounded[T]:
    """Build a bounded envelope from data and retrieval metadata."""
    return Bounded(
        data=data,
        total=total,
        cursor=cursor,
        next=next_token,
        has_more=has_more,
        truncated=truncated,
        freshness=freshness,
        hint=hint,
        untrusted=untrusted,
    )


def render_view(view: Any) -> Any:
    """Turn a V value into plain data when it declares a shape.

    Mappings/lists/scalars pass through unchanged; objects implementing
    ``as_dict`` use their own shape; Pydantic models are dumped in JSON mode;
    dataclasses are converted to dicts. Shells must call this instead of
    guessing ``jsonify`` behaviour.
    """
    if isinstance(view, View):
        return view.as_dict()
    dump = getattr(view, "model_dump", None)
    if callable(dump):
        try:
            return dump(mode="json")
        except TypeError:  # not a Pydantic-shaped model_dump
            return dump()
    if is_dataclass(view) and not isinstance(view, type):
        return asdict(view)
    return view


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
