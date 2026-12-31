# apps/console/src/rhosocial/agentplane_console/models/impl/__init__.py

"""One package per database the console's own tables support.

The convention matches the task-space storage and the activerecord backends:
``impl/<vendor>/`` owns everything specific to that database -- the named
queries that spell the console's tables and the ordered migration list.
PostgreSQL is the one implemented today
(:mod:`~rhosocial.agentplane_console.models.impl.postgres`); SQLite, MySQL and
the rest are siblings added when a deployment needs them, never edits of the
PostgreSQL package.

**The vendor is a deployment setting, not a guess.** ``ConsoleSettings``
carries ``db_vendor`` and startup resolves the schema package through
:meth:`SchemaVendors.for_vendor`; a vendor nobody wrote a package for is
refused at startup with the supported list, instead of falling back to another
database's grammar. ``SchemaModules.for_dialect`` stays available for a
connected backend whose vendor was named some other way (tests, diagnostics).
"""

from __future__ import annotations

from types import MappingProxyType
from typing import Any, ClassVar

#: ``vendor`` -> the package that spells the console's tables for it.
SUPPORTED: ClassVar[MappingProxyType] = MappingProxyType(
    {
        "postgres": "rhosocial.agentplane_console.models.impl.postgres",
    }
)


class SchemaVendors:
    """The databases a deployment may name for the console's own tables."""

    SUPPORTED = SUPPORTED

    @classmethod
    def for_vendor(cls, vendor: str) -> Any:
        """The schema package of one named database.

        A vendor with no package is refused here, at startup, rather than
        discovered as a broken deployment: the error names what exists.
        """
        from importlib import import_module

        normalised = str(vendor).strip().lower()
        module_name = cls.SUPPORTED.get(normalised)
        if module_name is None:
            raise ValueError(
                f"no console schema package for database {vendor!r}; "
                f"supported: {', '.join(sorted(cls.SUPPORTED))}"
            )
        return import_module(module_name)

    @classmethod
    def supported(cls) -> tuple[str, ...]:
        """The database names a deployment may configure."""
        return tuple(sorted(cls.SUPPORTED))


__all__ = ["SUPPORTED", "SchemaVendors"]
