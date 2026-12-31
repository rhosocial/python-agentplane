# apps/console/src/rhosocial/agentplane_console/models/impl/postgres/schema.py

"""The console's ``system_settings`` table, spelled for PostgreSQL.

Every function here is a named expression: the resolver injects the dialect,
the function returns a typed statement, and the backend CLI renders and applies
it. Nothing here derives from an ActiveRecord declaration and nothing here
executes: ``--dry-run`` prints the SQL, ``--force`` applies it.

    python -m rhosocial.activerecord.backend.impl.postgres named-expression \
        rhosocial.agentplane_console.models.impl.postgres.schema.system_settings \
        --force <connection arguments>

The columns must stay in step with ``AsyncSystemSetting`` in
``models/system_settings.py``. That model is the row the console reads and
writes; this is the table that holds it. PostgreSQL has no ``CREATE TABLE IF
NOT EXISTS`` (its dialect refuses the clause rather than dropping it), so a
second run fails instead of skipping: ``--dry-run`` first, or drop with
:func:`system_settings_drop` and recreate.

``SERIAL`` is what the existing deployments created (an integer key with a
sequence default). PostgreSQL 10+ also spells this ``GENERATED ... AS IDENTITY``;
that is a different column and would be a migration, not a fresh definition.
"""

from __future__ import annotations

from typing import Any

from rhosocial.activerecord.backend.expression import (
    ColumnConstraint,
    ColumnDefinition,
    ColumnNotNullConstraint,
    ColumnPrimaryKeyConstraint,
    CreateTableStatement,
    DropTableStatement,
    TableConstraint,
    TableUniqueConstraint,
)
from rhosocial.activerecord.backend.expression.objects import Table
from rhosocial.activerecord.backend.expression.types import (
    IntegerType,
    TextType,
    TimestampType,
    VarCharType,
)
from rhosocial.activerecord.backend.impl.postgres.expression.types import (
    PostgresSerialType,
)

#: The console's table; the one this module owns.
TABLE_NAME = "system_settings"

#: One settings key per namespace, anchored on the leftmost column.
UNIQUE_COLUMNS = ("namespace", "key")


def system_settings(dialect: Any) -> CreateTableStatement:
    """The typed ``CREATE TABLE system_settings`` statement."""
    return CreateTableStatement(
        dialect,
        table=Table(dialect, TABLE_NAME),
        columns=[
            ColumnDefinition(
                dialect,
                "created_at",
                TimestampType(dialect, precision=3),
                [ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect))],
            ),
            ColumnDefinition(
                dialect,
                "updated_at",
                TimestampType(dialect, precision=3),
                [ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect))],
            ),
            ColumnDefinition(
                dialect,
                "id",
                PostgresSerialType(dialect),
                [
                    ColumnConstraint(dialect, branch=ColumnPrimaryKeyConstraint(dialect)),
                    ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect)),
                ],
            ),
            ColumnDefinition(
                dialect,
                "namespace",
                VarCharType(dialect, length=64),
                [ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect))],
            ),
            ColumnDefinition(
                dialect,
                "key",
                VarCharType(dialect, length=128),
                [ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect))],
            ),
            ColumnDefinition(dialect, "value", TextType(dialect)),
            ColumnDefinition(dialect, "secret", TextType(dialect)),
            ColumnDefinition(dialect, "updated_by", IntegerType(dialect)),
        ],
        table_constraints=[
            TableConstraint(
                dialect,
                branch=TableUniqueConstraint(dialect, list(UNIQUE_COLUMNS)),
            )
        ],
    )


def system_settings_drop(dialect: Any) -> DropTableStatement:
    """The typed ``DROP TABLE IF EXISTS system_settings`` statement."""
    return DropTableStatement(
        dialect,
        table=Table(dialect, TABLE_NAME),
        if_exists=True,
    )


__all__ = ["TABLE_NAME", "UNIQUE_COLUMNS", "system_settings", "system_settings_drop"]
