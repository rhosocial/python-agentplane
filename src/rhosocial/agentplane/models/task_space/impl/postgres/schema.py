# src/rhosocial/agentplane/task_space_storage/schema.py

"""The task manager's tables, declared once as dialect-first named queries.

The columns are written bottom-up -- one :class:`ColumnDefinition` per column --
rather than derived from a model: the operational schema is a reviewed artifact.
:meth:`TaskQueueDDL.guard_model_fields` pins it to the record declarations, so a
field a model gains without a matching column fails in a test instead of at the
first insert.

Every statement is a **named query**: a module-level function that takes the
dialect first and returns one typed DDL expression. The same declaration
therefore renders to SQLite, PostgreSQL, MySQL and every other backend the
family supports, each dialect contributing its own spelling of a generated key,
a timestamp and a ``VARCHAR``.

Nothing here executes anything. Schema creation is a deployment step, and the
family's rule is that it runs through the backend's own CLI::

    python -m rhosocial.activerecord.backend.impl.<backend> named-expression \
        rhosocial.agentplane.task_space_storage.schema.task_run_queue <connection>

:class:`TaskQueueStatements` exists so a deployment (and a test) can ask for the
whole ordered set without repeating that knowledge, and
:class:`~rhosocial.agentplane.task_space_storage.migrations.TaskQueueDeployment`
turns it into the command list. Routing the statements through the library's
named-expression resolver is what keeps dialect spelling and execution inside
ActiveRecord's own seam.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from types import MappingProxyType
from typing import Any, ClassVar

from rhosocial.activerecord.backend.expression.objects import Index as IndexObject
from rhosocial.activerecord.backend.expression.objects import Table
from rhosocial.activerecord.backend.expression.statements import (
    AddColumnAction,
    AlterTableStatement,
    ColumnConstraint,
    ColumnDefaultConstraint,
    ColumnDefinition,
    ColumnNotNullConstraint,
    ColumnPrimaryKeyConstraint,
    CreateIndexStatement,
    CreateTableStatement,
    DropTableStatement,
)
from rhosocial.activerecord.backend.expression.types import (
    DataType,
    DateTimeType,
    IntegerType,
    TextType,
    TimestampType,
    VarCharType,
)
from rhosocial.activerecord.backend.suggestion import column_parts

from ...records import (
    ASYNC_QUEUE_MODELS,
    ERROR_LENGTH,
    NAME_LENGTH,
    QUEUE_MODELS,
    RUN_ID_LENGTH,
    STATE_LENGTH,
    TOKEN_LENGTH,
)

#: The table holding one queue entry per run.
QUEUE_TABLE = "task_run_queue"
#: The append-only history table of applied migrations.
HISTORY_TABLE = "task_queue_migrations"

#: What an entry with no application annotations holds: the empty container.
DEFAULT_ANNOTATIONS_TEXT = "{}"

#: Milliseconds, the largest timestamp precision every backend keeps.
STAMP_PRECISION = 3

#: ``(table, index name, columns)``.
Index = tuple[str, str, tuple[str, ...]]


class TaskQueueTables:
    """The tables and indexes the task manager owns, as pure data."""

    MODELS: tuple[Any, ...] = QUEUE_MODELS
    ASYNC_MODELS: tuple[Any, ...] = ASYNC_QUEUE_MODELS

    #: One queue entry per run: the primary integrity rule of the queue.
    UNIQUE_INDEXES: tuple[Index, ...] = ((QUEUE_TABLE, "uq_task_run_queue_run", ("run_id",)),)

    #: The reads a worker actually makes: ready entries, expired leases, one agent.
    SECONDARY_INDEXES: tuple[Index, ...] = (
        (QUEUE_TABLE, "ix_task_run_queue_ready", ("state", "available_at")),
        (QUEUE_TABLE, "ix_task_run_queue_lease", ("state", "lease_until")),
        (QUEUE_TABLE, "ix_task_run_queue_agent", ("agent_id", "state")),
    )

    INDEXES: tuple[Index, ...] = UNIQUE_INDEXES + SECONDARY_INDEXES

    @classmethod
    def table_names(cls) -> tuple[str, ...]:
        """Every table this package owns, in declaration order."""
        return tuple(model.table_name() for model in cls.MODELS)

    @classmethod
    def model_for(cls, table: str, *, async_track: bool = False) -> Any:
        """The record twin of one table on the requested track."""
        models = cls.ASYNC_MODELS if async_track else cls.MODELS
        for model in models:
            if model.table_name() == table:
                return model
        raise KeyError(f"no record model for table {table!r}")


class TaskQueueColumns:
    """The column vocabulary the named queries are written in (no I/O).

    The constraint order is the one a column clause reads in: ``DEFAULT``
    before ``NOT NULL``, the primary key before ``NOT NULL``.
    """

    @staticmethod
    def definition(
        dialect: Any,
        name: str,
        data_type: DataType,
        *,
        nullable: bool = False,
        default: Any = None,
        primary_key: bool = False,
        attributes: tuple[Any, ...] = (),
    ) -> ColumnDefinition:
        constraints: list[ColumnConstraint] = []
        if default is not None:
            constraints.append(
                ColumnConstraint(dialect, branch=ColumnDefaultConstraint(dialect, default))
            )
        if primary_key:
            constraints.append(
                ColumnConstraint(dialect, branch=ColumnPrimaryKeyConstraint(dialect))
            )
        if not nullable:
            constraints.append(ColumnConstraint(dialect, branch=ColumnNotNullConstraint(dialect)))
        return ColumnDefinition(
            dialect, name, data_type, constraints=constraints, attributes=list(attributes)
        )

    @classmethod
    def identifier(cls, dialect: Any, name: str = "id") -> ColumnDefinition:
        """The database-generated key: the dialect's own storage type and mechanism."""
        data_type, attributes = column_parts(dialect, IntegerType(dialect))
        return cls.definition(
            dialect, name, data_type, primary_key=True, attributes=tuple(attributes)
        )

    @classmethod
    def key(cls, dialect: Any, name: str) -> ColumnDefinition:
        """A primary key the application supplies: a plain ``INTEGER PRIMARY KEY``."""
        return cls.definition(dialect, name, IntegerType(dialect), primary_key=True)

    @classmethod
    def integer(
        cls,
        dialect: Any,
        name: str,
        *,
        nullable: bool = False,
        default: int | None = None,
    ) -> ColumnDefinition:
        return cls.definition(
            dialect, name, IntegerType(dialect), nullable=nullable, default=default
        )

    @classmethod
    def string(
        cls,
        dialect: Any,
        name: str,
        length: int,
        *,
        nullable: bool = False,
        default: str | None = None,
    ) -> ColumnDefinition:
        return cls.definition(
            dialect, name, VarCharType(dialect, length), nullable=nullable, default=default
        )

    @classmethod
    def text(
        cls,
        dialect: Any,
        name: str,
        *,
        nullable: bool = False,
        default: str | None = None,
    ) -> ColumnDefinition:
        return cls.definition(dialect, name, TextType(dialect), nullable=nullable, default=default)

    @classmethod
    def stamp(cls, dialect: Any, name: str) -> ColumnDefinition:
        """A required ``TIMESTAMP(3)`` column."""
        return cls.definition(dialect, name, TimestampType(dialect, STAMP_PRECISION))

    @classmethod
    def moment(cls, dialect: Any, name: str) -> ColumnDefinition:
        """A nullable timestamp at the driver's default precision."""
        return cls.definition(dialect, name, DateTimeType(dialect), nullable=True)


# ---- named queries -----------------------------------------------------------


def task_run_queue(dialect: Any, *, if_not_exists: bool = True) -> CreateTableStatement:
    """The ``CREATE TABLE`` for ``task_run_queue``."""
    return CreateTableStatement(
        dialect,
        Table(dialect, QUEUE_TABLE),
        [
            TaskQueueColumns.stamp(dialect, "created_at"),
            TaskQueueColumns.stamp(dialect, "updated_at"),
            TaskQueueColumns.string(dialect, "run_id", RUN_ID_LENGTH),
            TaskQueueColumns.string(dialect, "agent_id", NAME_LENGTH),
            TaskQueueColumns.string(dialect, "state", STATE_LENGTH, default="queued"),
            TaskQueueColumns.integer(dialect, "priority", default=0),
            TaskQueueColumns.integer(dialect, "attempts", default=0),
            TaskQueueColumns.integer(dialect, "max_attempts", default=3),
            TaskQueueColumns.stamp(dialect, "available_at"),
            TaskQueueColumns.string(dialect, "worker_id", NAME_LENGTH, default=""),
            TaskQueueColumns.string(dialect, "lease_token", TOKEN_LENGTH, default=""),
            TaskQueueColumns.moment(dialect, "claimed_at"),
            TaskQueueColumns.moment(dialect, "lease_until"),
            TaskQueueColumns.string(dialect, "last_error", ERROR_LENGTH, default=""),
            TaskQueueColumns.text(dialect, "annotations", default=DEFAULT_ANNOTATIONS_TEXT),
            TaskQueueColumns.moment(dialect, "finished_at"),
            TaskQueueColumns.identifier(dialect),
        ],
        if_not_exists=if_not_exists,
    )


def task_queue_migrations(dialect: Any, *, if_not_exists: bool = True) -> CreateTableStatement:
    """The ``CREATE TABLE`` for the migration history ``task_queue_migrations``."""
    return CreateTableStatement(
        dialect,
        Table(dialect, HISTORY_TABLE),
        [
            TaskQueueColumns.key(dialect, "version"),
            TaskQueueColumns.string(dialect, "name", 200),
            TaskQueueColumns.moment(dialect, "applied_at"),
        ],
        if_not_exists=if_not_exists,
    )


def drop_task_queue_table(
    dialect: Any, *, table: str, if_exists: bool = True
) -> DropTableStatement:
    """The ``DROP TABLE`` for one of the tables this package owns."""
    return DropTableStatement(dialect, Table(dialect, table), if_exists=if_exists)


def create_task_queue_index(
    dialect: Any,
    *,
    table: str,
    name: str,
    columns: str,
    unique: bool = False,
    if_not_exists: bool = True,
) -> CreateIndexStatement:
    """One ``CREATE INDEX``; ``columns`` is the comma-separated column list.

    Indexes stay idempotent (``IF NOT EXISTS``) because provisioning and every
    migration step ask for them again; a repeated run adds nothing.
    """
    return CreateIndexStatement(
        dialect,
        index=IndexObject(dialect, name),
        table=Table(dialect, table),
        columns=[column.strip() for column in columns.split(",") if column.strip()],
        unique=unique,
        if_not_exists=if_not_exists,
    )


def add_task_queue_column(dialect: Any, *, table: str, column: str) -> AlterTableStatement:
    """``ALTER TABLE ... ADD COLUMN`` for one column a migration step introduces.

    The column definition is the one the table's own ``CREATE`` declares, so a
    step that adds it and a fresh database that creates it cannot disagree.
    """
    statement = TaskQueueDDL.create_statement(dialect, table, if_not_exists=False)
    for definition in statement.columns:
        if definition.name == column:
            return AlterTableStatement(
                dialect,
                Table(dialect, table),
                AddColumnAction(dialect, column=definition),
            )
    raise KeyError(f"no column {column!r} in the named CREATE query for {table!r}")


class TaskQueueDDL:
    """The named queries this package provisions with, as one registry.

    Nothing here talks to a backend: each accessor returns one typed statement,
    and rendering it (``statement.to_sql()``) is the dry run.
    """

    #: ``table name`` -> the named query that creates it.
    CREATE: ClassVar[Mapping[str, Callable[..., CreateTableStatement]]] = MappingProxyType(
        {
            QUEUE_TABLE: task_run_queue,
            HISTORY_TABLE: task_queue_migrations,
        }
    )

    @classmethod
    def create_statement(
        cls, dialect: Any, table: str, *, if_not_exists: bool = True
    ) -> CreateTableStatement:
        """The ``CREATE TABLE`` a table's named query spells."""
        query = cls.CREATE.get(table)
        if query is None:
            raise KeyError(f"no named CREATE query for table {table!r}")
        return query(dialect, if_not_exists=if_not_exists)

    @classmethod
    def drop_statement(
        cls, dialect: Any, table: str, *, if_exists: bool = True
    ) -> DropTableStatement:
        """The ``DROP TABLE`` for one table this package owns."""
        return drop_task_queue_table(dialect, table=table, if_exists=if_exists)

    @classmethod
    def index_statements(
        cls, dialect: Any, indexes: tuple[Index, ...] | None = None
    ) -> tuple[CreateIndexStatement, ...]:
        """One ``CREATE INDEX`` per declared index."""
        selected = indexes if indexes is not None else TaskQueueTables.INDEXES
        unique = {(table, name) for table, name, _ in TaskQueueTables.UNIQUE_INDEXES}
        return tuple(
            create_task_queue_index(
                dialect,
                table=table,
                name=name,
                columns=",".join(columns),
                unique=(table, name) in unique,
            )
            for table, name, columns in selected
        )

    @classmethod
    def guard_model_fields(cls, dialect: Any) -> tuple[str, ...]:
        """Every place a named query and a record declaration disagree.

        The columns are written here and the fields are declared on the
        records; the two sets must be equal per table, or a query selects a
        column the schema never created. Returns the disagreements (empty when
        they agree) so a test can report all of them at once.
        """
        mismatches: list[str] = []
        for model in TaskQueueTables.MODELS:
            table = model.table_name()
            statement = cls.create_statement(dialect, table)
            written = {column.name for column in statement.columns}
            declared = {model.column_name(field) for field in model.ddl_field_names()}
            for column in sorted(declared - written):
                mismatches.append(f"{table}.{column}: declared by the model, missing from DDL")
            for column in sorted(written - declared):
                mismatches.append(f"{table}.{column}: created by DDL, not declared by the model")
        return tuple(mismatches)


class TaskQueueStatements:
    """The ordered statement set a deployment renders, as typed expressions.

    Tables come before the indexes that name them. Nothing executes here: a
    deployment hands these to the backend CLI (or a test renders them through
    the same named-expression path), so the ORDER exists once.
    """

    @classmethod
    def tables(cls, dialect: Any, models: tuple[Any, ...] | None = None) -> tuple[Any, ...]:
        """One ``CREATE TABLE`` per table, in declaration order."""
        selected = models if models is not None else TaskQueueTables.MODELS
        return tuple(
            TaskQueueDDL.create_statement(dialect, model.table_name()) for model in selected
        )

    @classmethod
    def indexes(cls, dialect: Any) -> tuple[Any, ...]:
        """One ``CREATE INDEX`` per declared index."""
        return TaskQueueDDL.index_statements(dialect)

    @classmethod
    def all(cls, dialect: Any) -> tuple[Any, ...]:
        """Tables then indexes: the whole provisioning set."""
        return cls.tables(dialect) + cls.indexes(dialect)


__all__ = [
    "HISTORY_TABLE",
    "QUEUE_TABLE",
    "STAMP_PRECISION",
    "Index",
    "TaskQueueColumns",
    "TaskQueueDDL",
    "TaskQueueStatements",
    "TaskQueueTables",
    "add_task_queue_column",
    "create_task_queue_index",
    "drop_task_queue_table",
    "task_queue_migrations",
    "task_run_queue",
]
