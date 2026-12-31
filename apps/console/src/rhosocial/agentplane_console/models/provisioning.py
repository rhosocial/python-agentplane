# apps/console/src/rhosocial/agentplane_console/models/provisioning.py

"""The console's own tables, applied to one backend as an ordered deployment step.

Schema creation is a deployment step, not something the running console does.
The dialect-neutral half lives here; the spelling of each table lives in
``models/impl/<vendor>``:

- :mod:`rhosocial.agentplane_console.models.impl.postgres` -- the deployment.

The console targets PostgreSQL only. A second database is a sibling package
under ``models/impl`` (``impl/<vendor>/``), matching the task-space storage and
the activerecord backends; nothing in the PostgreSQL package is edited for it.
The vendor is named explicitly through :class:`SchemaVendors`, never guessed.

Applying the declarations is the backend CLI's job::

    python -m rhosocial.activerecord.backend.impl.postgres named-expression \
        rhosocial.agentplane_console.models.impl.postgres.schema.system_settings \
        <connection arguments>

The deployment runs that through ``agentplane-console db init`` instead, so a
second deploy is a no-op: PostgreSQL's dialect refuses ``CREATE TABLE IF NOT
EXISTS``, and the console-owned step asks the introspector before it writes.

Tests resolve the same definitions programmatically against the PostgreSQL
scenario (``resolve_named_expression`` plus a backend execute), so the table is
spelled once. A capability a backend cannot express is left out of that
backend's module and reported, never papered over by a shared helper.

The console owns only ``system_settings``. The identity schema
(``rhosocial.user``) belongs to the identity application, which publishes its
own definitions.
"""

from __future__ import annotations

import importlib
from typing import Any

from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

from .impl import SchemaVendors

__all__ = ["SchemaModules", "SchemaProvisioner", "SchemaVendors"]


class SchemaModules:
    """The module that spells the console's tables for one dialect.

    A backend without a module here has no console schema definition, and the
    caller is told so rather than handed another backend's spelling.
    """

    BY_DIALECT = {
        "postgres": "rhosocial.agentplane_console.models.impl.postgres",
    }

    @classmethod
    def for_dialect(cls, dialect: Any) -> Any:
        """The schema module that speaks *dialect*'s own DDL."""
        name = str(getattr(dialect, "name", "")).lower()
        for marker, module_name in cls.BY_DIALECT.items():
            if marker in name:
                return importlib.import_module(module_name)
        raise ValueError(f"no console schema module for dialect {name!r}")


class SchemaProvisioner:
    """Apply the console's own definitions to one backend, once.

    The steps are the ordered migration list the vendor package declares
    (``models/impl/<vendor>/migration.py``); this object decides the existence
    question and executes, never renders a statement itself. PostgreSQL refuses
    ``CREATE TABLE IF NOT EXISTS``, so the guard is the introspector rather than
    a clause: a second run answers "already present" and writes nothing. A
    backend without an introspector is refused by the backend library when the
    existence question is asked, which is the honest answer -- the tables cannot
    be provisioned idempotently there.
    """

    def __init__(
        self, backend: Any, *, schema_name: str | None = None, vendor: str | None = None
    ) -> None:
        self._backend = backend
        self._schema_name = schema_name
        self._vendor = vendor

    @property
    def definitions(self) -> Any:
        """The schema package this deployment named, or the one the dialect speaks."""
        if self._vendor is not None:
            return SchemaVendors.for_vendor(self._vendor)
        return SchemaModules.for_dialect(self._backend.dialect)

    @property
    def table_name(self) -> str:
        """The console's table, as this backend spells it."""
        return self.definitions.TABLE_NAME

    async def provision(self) -> bool:
        """Create the absent tables in declared order; True when this call created one."""
        definitions = self.definitions
        introspector = self._backend.introspector
        created = False
        for step in definitions.MIGRATIONS:
            if await introspector.table_exists(step.table, self._schema_name):
                continue
            sql, params = step.statement(self._backend.dialect).to_sql()
            await self._backend.execute(
                sql,
                params,
                options=ExecutionOptions(stmt_type=StatementType.DDL),
            )
            created = True
        if created:
            clear = getattr(introspector, "clear_cache", None)
            if callable(clear):
                clear()
        return created
