# apps/console/src/rhosocial/agentplane_console/schema/sqlite.py

"""The same ``system_settings`` table, spelled for SQLite.

Tests and local runs use SQLite; the deployment uses PostgreSQL
(:mod:`rhosocial.agentplane_console.schema.postgres`). The two modules are
separate on purpose: each uses its own backend's DDL, so neither pretends the
other's grammar exists.

    python -m rhosocial.activerecord.backend.impl.sqlite named-expression \
        rhosocial.agentplane_console.schema.sqlite.system_settings \
        --db-file console.db --force

SQLite expresses what PostgreSQL does not here: ``IF NOT EXISTS`` on the table
(so the definition is idempotent) and the rowid alias ``AUTOINCREMENT`` after
``INTEGER PRIMARY KEY``. It renders ``VARCHAR(n)`` and ``TIMESTAMP(3)`` with
SQLite's own affinities, which is exactly what the dialect is for.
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
from rhosocial.activerecord.backend.impl.sqlite.expression import (
    SQLiteAutoIncrementClause,
)

#: The console's table; the one this module owns.
TABLE_NAME = "system_settings"

#: One settings key per namespace, anchored on the leftmost column.
UNIQUE_COLUMNS = ("namespace", "key")


def system_settings(dialect: Any) -> CreateTableStatement:
    """The typed ``CREATE TABLE IF NOT EXISTS system_settings`` statement."""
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
                IntegerType(dialect),
                [
                    ColumnConstraint(dialect, branch=ColumnPrimaryKeyConstraint(dialect)),
                    ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect)),
                ],
                attributes=[SQLiteAutoIncrementClause(dialect)],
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
        if_not_exists=True,
    )


def system_settings_drop(dialect: Any) -> DropTableStatement:
    """The typed ``DROP TABLE IF EXISTS system_settings`` statement."""
    return DropTableStatement(
        dialect,
        table=Table(dialect, TABLE_NAME),
        if_exists=True,
    )


__all__ = ["TABLE_NAME", "UNIQUE_COLUMNS", "system_settings", "system_settings_drop"]
