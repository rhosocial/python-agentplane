# src/rhosocial/agentplane/task_space/catalog.py

"""Task-space version catalog ports and the reusable in-memory ledger.

The catalog is the authority for which version new runs resolve to. Only an
``active`` version accepts new runs; activating a version automatically moves
the previous active version to ``deprecated`` so existing runs can finish while
new runs use the new release. Old versions stay in the catalog until retired.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol, runtime_checkable

from ..assist.turns import IsoInstant
from ..errors import ValidationError
from .definitions import TaskSpaceStatus, TaskSpaceVersion
from .runs import (
    TaskSpaceNotFound,
    TaskSpaceVersionConflict,
    TaskSpaceVersionNotFound,
)


@runtime_checkable
class TaskSpaceCatalog(Protocol):
    """Synchronous persistence port for task-space versions."""

    def add(self, version: TaskSpaceVersion) -> TaskSpaceVersion: ...

    def get(self, agent_id: str, version: int) -> TaskSpaceVersion | None: ...

    def active(self, agent_id: str) -> TaskSpaceVersion | None: ...

    def versions(self, agent_id: str) -> tuple[TaskSpaceVersion, ...]: ...

    def transition(
        self,
        agent_id: str,
        version: int,
        target: TaskSpaceStatus,
        *,
        at: datetime,
    ) -> TaskSpaceVersion: ...


@runtime_checkable
class AsyncTaskSpaceCatalog(Protocol):
    """Asynchronous persistence port; same methods as :class:`TaskSpaceCatalog`."""

    async def add(self, version: TaskSpaceVersion) -> TaskSpaceVersion: ...

    async def get(self, agent_id: str, version: int) -> TaskSpaceVersion | None: ...

    async def active(self, agent_id: str) -> TaskSpaceVersion | None: ...

    async def versions(self, agent_id: str) -> tuple[TaskSpaceVersion, ...]: ...

    async def transition(
        self,
        agent_id: str,
        version: int,
        target: TaskSpaceStatus,
        *,
        at: datetime,
    ) -> TaskSpaceVersion: ...


class TaskSpaceLedger:
    """The reusable state and rules behind the in-memory catalog adapters."""

    def __init__(self) -> None:
        self._versions: dict[tuple[str, int], TaskSpaceVersion] = {}

    def add(self, version: TaskSpaceVersion) -> TaskSpaceVersion:
        if not isinstance(version, TaskSpaceVersion):
            raise ValidationError(f"catalog adds TaskSpaceVersion, got {version!r}")
        if version.status is not TaskSpaceStatus.DRAFT:
            raise TaskSpaceVersionConflict(
                "new task space versions must be added as draft",
                details={"agent_id": version.agent_id, "version": version.version},
            )
        key = (version.agent_id, version.version)
        if key in self._versions:
            raise TaskSpaceVersionConflict(
                f"task space {version.agent_id!r} already has version {version.version}",
                details={"agent_id": version.agent_id, "version": version.version},
            )
        existing = [item for item in self._versions.values() if item.agent_id == version.agent_id]
        if existing and version.version <= max(item.version for item in existing):
            raise TaskSpaceVersionConflict(
                "a new task space version must be greater than every existing version",
                details={
                    "agent_id": version.agent_id,
                    "version": version.version,
                    "highest": max(item.version for item in existing),
                },
            )
        stored = version.model_copy(deep=True)
        self._versions[key] = stored
        return stored.model_copy(deep=True)

    def get(self, agent_id: str, version: int) -> TaskSpaceVersion | None:
        found = self._versions.get((agent_id, version))
        return None if found is None else found.model_copy(deep=True)

    def active(self, agent_id: str) -> TaskSpaceVersion | None:
        matches = [
            item
            for item in self._versions.values()
            if item.agent_id == agent_id and item.status is TaskSpaceStatus.ACTIVE
        ]
        if not matches:
            return None
        return max(matches, key=lambda item: item.version).model_copy(deep=True)

    def versions(self, agent_id: str) -> tuple[TaskSpaceVersion, ...]:
        if not any(key[0] == agent_id for key in self._versions):
            raise TaskSpaceNotFound(agent_id)
        matching = [item for item in self._versions.values() if item.agent_id == agent_id]
        return tuple(
            item.model_copy(deep=True) for item in sorted(matching, key=lambda item: item.version)
        )

    def transition(
        self,
        agent_id: str,
        version: int,
        target: TaskSpaceStatus,
        *,
        at: datetime,
    ) -> TaskSpaceVersion:
        if not isinstance(target, TaskSpaceStatus):
            raise ValidationError(f"task space target must be TaskSpaceStatus, got {target!r}")
        instant = IsoInstant.normalize(at, where="task space transition at")
        current = self._versions.get((agent_id, version))
        if current is None:
            raise TaskSpaceVersionNotFound(agent_id, version)
        if not current.status.can_move_to(target):
            raise TaskSpaceVersionConflict(
                f"task space version cannot move from {current.status.value} to {target.value}",
                details={
                    "agent_id": agent_id,
                    "version": version,
                    "from": current.status.value,
                    "to": target.value,
                },
            )
        if instant < (current.updated_at or current.created_at):
            raise ValidationError("task space transition at must not precede the version update")
        if target is TaskSpaceStatus.ACTIVE:
            for key, item in list(self._versions.items()):
                if (
                    item.agent_id == agent_id
                    and item.version != version
                    and item.status is TaskSpaceStatus.ACTIVE
                ):
                    if instant < (item.updated_at or item.created_at):
                        raise ValidationError(
                            "task space transition at must not precede the version update",
                            details={"agent_id": agent_id, "version": item.version},
                        )
                    deprecated = TaskSpaceVersion.model_validate(
                        {
                            **item.model_dump(),
                            "status": TaskSpaceStatus.DEPRECATED,
                            "updated_at": instant,
                            "deprecated_at": instant,
                        }
                    ).model_copy(deep=True)
                    self._versions[key] = deprecated
        changes: dict[str, object] = {"status": target, "updated_at": instant}
        if target is TaskSpaceStatus.ACTIVE:
            changes["activated_at"] = instant
        elif target is TaskSpaceStatus.DEPRECATED:
            changes["deprecated_at"] = instant
        elif target is TaskSpaceStatus.RETIRED:
            changes["retired_at"] = instant
        updated = TaskSpaceVersion.model_validate({**current.model_dump(), **changes}).model_copy(
            deep=True
        )
        self._versions[(agent_id, version)] = updated
        return updated.model_copy(deep=True)
