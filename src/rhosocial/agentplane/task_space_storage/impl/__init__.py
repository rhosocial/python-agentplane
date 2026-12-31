# src/rhosocial/agentplane/task_space_storage/impl/__init__.py

"""One package per database the task-space storage supports.

The convention matches the console's schema and the activerecord backends:
``impl/<vendor>/`` owns everything specific to that database -- the record
definitions, the column vocabulary and named queries, the migration list, the
storage module and the manager twins. A second database is a sibling here, never
an edit of this package.

**The vendor is a deployment setting.** An application names it once at
startup (:dataset:`TaskSpaceStorages.for_vendor`) and receives the package whose
records, named queries and deployment steps it then uses; a vendor nobody wrote
a package for is refused there, with the supported list, rather than discovered
as a broken deployment. PostgreSQL is the one implemented today
(:mod:`~rhosocial.agentplane.task_space_storage.impl.postgres`).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, ClassVar

#: ``vendor`` -> the package that owns that database's implementation.
SUPPORTED: ClassVar[MappingProxyType] = MappingProxyType(
    {
        "postgres": "rhosocial.agentplane.task_space_storage.impl.postgres",
    }
)


class TaskSpaceStorages:
    """The databases a deployment may name for the task-space storage."""

    SUPPORTED = SUPPORTED

    @classmethod
    def for_vendor(cls, vendor: str) -> Any:
        """The implementation package of one named database.

        A vendor with no package is refused here, at startup, rather than
        discovered later as a broken deployment.
        """
        from importlib import import_module

        normalised = str(vendor).strip().lower()
        module_name = cls.SUPPORTED.get(normalised)
        if module_name is None:
            raise ValueError(
                f"no task-space storage package for database {vendor!r}; "
                f"supported: {', '.join(sorted(cls.SUPPORTED))}"
            )
        return import_module(module_name)

    @classmethod
    def supported(cls) -> tuple[str, ...]:
        """The database names a deployment may configure."""
        return tuple(sorted(cls.SUPPORTED))


__all__ = ["SUPPORTED", "TaskSpaceStorages"]
