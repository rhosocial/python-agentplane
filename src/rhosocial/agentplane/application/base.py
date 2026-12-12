# src/rhosocial/agentplane/application/base.py

"""Track-neutral assembly validation and inventory.

This module imports neither track's Application; it only reads ``MountedAction``
attributes (``spec`` + ``surface``) structurally.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from typing import Any, Protocol

from ..actions import ActionSpec
from ..errors import NotFound, ValidationError


class MountedActionLike(Protocol):
    @property
    def spec(self) -> ActionSpec: ...

    @property
    def surface(self) -> str: ...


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


def inventory(actions: Iterable[MountedActionLike]) -> list[dict[str, Any]]:
    """Deterministic route/tool/command inventory."""
    rows = []
    for mounted in actions:
        row = mounted.spec.as_dict()
        row["surface"] = mounted.surface
        rows.append(row)
    return sorted(rows, key=lambda row: str(row["id"]))
