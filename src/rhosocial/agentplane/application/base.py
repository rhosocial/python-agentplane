# src/rhosocial/agentplane/application/base.py

"""Track-neutral assembly validation and inventory.

This module imports neither track's Application; it only reads ``MountedAction``
attributes (``spec`` + ``surface``) structurally.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from typing import Any, Protocol, runtime_checkable

from ..actions import ActionSpec
from ..errors import NotFound, ValidationError

#: Protocol names an ActionSpec may bind, in inventory order.
PROTOCOLS = ("rest", "cli", "mcp", "web")


class MountedActionLike(Protocol):
    @property
    def spec(self) -> ActionSpec: ...

    @property
    def surface(self) -> str: ...


@runtime_checkable
class StorageHolder(Protocol):
    """An assembly root that carries a storage seam (a Container of either track).

    The Applications accept any container object, including a test stub that
    holds no storage at all; this structural type is what tells the two apart
    without probing for an attribute.
    """

    storage: Any


def validate_mounted(
    actions: Iterable[MountedActionLike],
    surfaces: Mapping[str, Any],
    track: str,
) -> dict[str, MountedActionLike]:
    """Validate assembly invariants and return the id -> mounted map."""
    seen: dict[str, MountedActionLike] = {}
    for mounted in actions:
        spec = mounted.spec
        if spec.id in seen:
            raise ValidationError(
                f"duplicate action id {spec.id!r}",
                details={"action": spec.id},
            )
        seen[spec.id] = mounted
        if spec.track != track:
            raise TypeError(
                f"action {spec.id!r} declares track={spec.track!r}; "
                f"this Application accepts track={track!r} only"
            )
        is_async = inspect.iscoroutinefunction(spec.action.run)
        if track == "sync" and is_async:
            raise TypeError(
                f"action {spec.id!r} is declared sync but its run() is a coroutine function"
            )
        if track == "async" and not is_async:
            raise TypeError(
                f"action {spec.id!r} is declared async but its run() is not a coroutine function"
            )
        if mounted.surface not in surfaces:
            raise ValidationError(
                f"action {spec.id!r} references unknown surface {mounted.surface!r}",
                details={"action": spec.id, "surface": mounted.surface},
            )
    return seen


def find_mounted(
    by_id: Mapping[str, MountedActionLike],
    action_id: str,
) -> MountedActionLike:
    mounted = by_id.get(action_id)
    if mounted is None:
        raise NotFound(
            f"unknown action {action_id!r}",
            details={"action": action_id},
        )
    return mounted


def inventory(
    actions: Iterable[MountedActionLike],
    protocol: str | None = None,
) -> list[dict[str, Any]]:
    """Deterministic route/tool/command inventory.

    With ``protocol`` given, only actions bound to that protocol are listed;
    an unknown protocol name is a hard error rather than an empty list.
    """
    if protocol is not None and protocol not in PROTOCOLS:
        raise ValidationError(
            f"unknown protocol {protocol!r}",
            details={"protocol": protocol, "known": list(PROTOCOLS)},
        )
    rows = []
    for mounted in actions:
        spec = mounted.spec
        if protocol is not None:
            binding = spec.binding_for(protocol)
            if binding is None or protocol not in spec.surfaces:
                continue
        row = spec.as_dict()
        row["surface"] = mounted.surface
        rows.append(row)
    return sorted(rows, key=lambda row: str(row["id"]))


def default_resources(container: Any) -> dict[str, Any]:
    """The request-scoped handles an Application hands to every Action.

    Only ``db`` is framework-defined: it is the storage seam, which satisfies
    the ``ConnectionSource`` shape (``connection(timeout=...)``). An Action
    borrows inside its SQL section; no shell opens a request-level scope (D12).

    ``container`` is read as :class:`StorageHolder`: a Container of either
    track qualifies, and a stub that carries no storage simply contributes
    nothing.
    """
    resources: dict[str, Any] = {}
    if isinstance(container, StorageHolder) and container.storage is not None:
        resources["db"] = container.storage
    return resources
