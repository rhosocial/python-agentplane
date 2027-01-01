# src/rhosocial/agentplane/task_space_storage/migrations.py

"""Versioned schema migrations for the task-manager tables, as declarations.

Each migration is one immutable step recorded in ``task_queue_migrations``: the
history table is the only source of truth about what has been applied, so a
migration stays append-only once deployed -- a change is a new migration, never
an edit of an applied one.

Two planes, deliberately kept apart:

* **DDL is a deployment step.** The family's rule is that tables are created by
  the backend's own ``named-expression`` CLI from the declarations in
  :mod:`rhosocial.agentplane.models.task_space.impl.postgres.schema`; this
  module turns those declarations into the ordered
  :class:`TaskQueueSchemaStep` list a deployment runs, and never renders or
  executes them itself.
* **The version rows are ActiveRecord.** :class:`TaskQueueHistory` reads and
  writes ``task_queue_migrations`` through the record model: two tracks, same
  methods, no backend handle and no statement text.

**Schema target.** :class:`TaskQueueDeployment`, the migrators and the history
records accept an optional ``schema=``. When given it is carried on every step
as the named query's ``schema`` parameter and bound to the record twins for the
duration of the run, so DDL and version rows land in the same application
schema. On a dialect with no schema namespace (SQLite) the declarations keep
names unqualified; see
:class:`~rhosocial.agentplane.models.task_space.placement.TaskQueueSchemaPlacement`.

**The migration contract.** A migration's ``tables`` are created from the
current ``CREATE`` declarations, which always carry every column the record
models declare. ``add_columns`` exists for databases that created a table
before that column was declared. Therefore a migration run that creates a table
in the same pass already has those columns: the migrator skips ``add_columns``
for any table it created during that run, and a fresh database never issues an
``ALTER TABLE ... ADD COLUMN`` for a column its ``CREATE TABLE`` already has.
A database that already recorded the creating migration still receives the
``ALTER`` for every column it lacks. The migration list stays append-only; a
fresh database and an upgrade from a pre-column database both converge on the
same current declarations.

The synchronous and asynchronous histories are twins with identical method
names; the migration list itself is pure data shared by both. An application
that adds its own extensions writes another migration list next to this one.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from rhosocial.activerecord.backend.errors import QueryError

from ...placement import TaskQueueSchemaScope
from ...records import AsyncTaskQueueMigrationRecord, QueueTimes, TaskQueueMigrationRecord
from .schema import HISTORY_TABLE, QUEUE_TABLE, TaskQueueDDL, TaskQueueTables

#: One column a migration adds to an existing table: ``(table, column)``.
AddedColumn = tuple[str, str]

#: The module a deployment resolves named queries from.
SCHEMA_MODULE = "rhosocial.agentplane.models.task_space.impl.postgres.schema"


@dataclass(frozen=True)
class TaskQueueMigration:
    """One append-only schema step.

    ``tables`` names the tables this step creates (the declarations carry
    ``IF NOT EXISTS``, so a repeated run is a no-op); ``add_columns`` names
    columns a step adds to a table that already exists. The deployment answers
    both from the table's named query, so the topologies cannot drift.
    """

    version: int
    name: str
    tables: tuple[str, ...] = ()
    add_columns: tuple[AddedColumn, ...] = ()


class TaskQueueMigrations:
    """The ordered migration list, shared by both tracks."""

    MIGRATIONS: tuple[TaskQueueMigration, ...] = (
        TaskQueueMigration(
            version=1,
            name="task run queue and its migration history",
            tables=(QUEUE_TABLE, HISTORY_TABLE),
        ),
        TaskQueueMigration(
            version=2,
            name="application annotations on the queue entry",
            add_columns=(("task_run_queue", "annotations"),),
        ),
    )

    @classmethod
    def latest_version(cls) -> int:
        return max(migration.version for migration in cls.MIGRATIONS)

    @classmethod
    def pending(cls, applied: set[int]) -> tuple[TaskQueueMigration, ...]:
        return tuple(migration for migration in cls.MIGRATIONS if migration.version not in applied)

    @classmethod
    def versioned(cls, version: int) -> TaskQueueMigration:
        """The declared step, or ``KeyError`` for a version nobody wrote."""
        for migration in cls.MIGRATIONS:
            if migration.version == version:
                return migration
        raise KeyError(f"no task-queue migration {version!r}")


@dataclass(frozen=True)
class TaskQueueSchemaStep:
    """One named expression a deployment asks the backend CLI to run.

    ``expression`` is the dotted name the CLI resolves; ``parameters`` are the
    ``(name, value)`` pairs it binds. Nothing here holds SQL: the CLI resolves
    the function, the function returns a typed statement, and the backend
    renders it for its own dialect.
    """

    expression: str
    parameters: tuple[tuple[str, object], ...] = ()

    def command(self, backend_module: str) -> str:
        """The backend CLI line that runs this step (connection args appended by the caller)."""
        parts = [f"python -m {backend_module} named-expression", self.expression]
        for name, value in self.parameters:
            parts.append(f"--param {name}={self.rendered(value)}")
        return " ".join(parts)

    @staticmethod
    def rendered(value: object) -> str:
        """One parameter value as the CLI spells it."""
        if isinstance(value, bool):
            return "true" if value else "false"
        return str(value)


class TaskQueueDeployment:
    """The schema steps a deployment runs, in dependency order.

    Tables first, then the indexes that name them. Every step accepts an
    optional ``schema=``; when given it becomes the named query's ``schema``
    parameter, so the same list provisions the queue in an application's own
    schema (for example ``schema="nlq"``) instead of the connection default.
    The version rows are written afterwards by :class:`TaskQueueHistory`, so a
    repeated deployment finds the tables present (the declarations carry
    ``IF NOT EXISTS``) and only the history grows.
    """

    SCHEMA_MODULE = SCHEMA_MODULE

    @staticmethod
    def _schema_parameter(schema: str | None) -> tuple[tuple[str, object], ...]:
        """The ``schema`` parameter pair when a schema target was named."""
        return (("schema", schema),) if schema is not None else ()

    @classmethod
    def table_steps(cls, *, schema: str | None = None) -> tuple[TaskQueueSchemaStep, ...]:
        """One step per table, named after the query that creates it."""
        parameters = cls._schema_parameter(schema)
        return tuple(
            TaskQueueSchemaStep(
                f"{SCHEMA_MODULE}.{TaskQueueDDL.CREATE[table].__name__}",
                parameters,
            )
            for table in TaskQueueTables.table_names()
        )

    @classmethod
    def index_steps(cls, *, schema: str | None = None) -> tuple[TaskQueueSchemaStep, ...]:
        """One step per declared index, as the shared ``create_task_queue_index`` query."""
        unique = {(table, name) for table, name, _ in TaskQueueTables.UNIQUE_INDEXES}
        steps: list[TaskQueueSchemaStep] = []
        for table, name, columns in TaskQueueTables.INDEXES:
            parameters: tuple[tuple[str, object], ...] = (
                ("table", table),
                ("name", name),
                ("columns", ",".join(columns)),
            )
            if (table, name) in unique:
                parameters = parameters + (("unique", True),)
            parameters = parameters + cls._schema_parameter(schema)
            steps.append(
                TaskQueueSchemaStep(f"{SCHEMA_MODULE}.create_task_queue_index", parameters)
            )
        return tuple(steps)

    @classmethod
    def steps(cls, *, schema: str | None = None) -> tuple[TaskQueueSchemaStep, ...]:
        """Tables then indexes: the whole provisioning run."""
        return cls.table_steps(schema=schema) + cls.index_steps(schema=schema)

    @classmethod
    def steps_for(
        cls,
        migration: TaskQueueMigration,
        *,
        schema: str | None = None,
        created_tables: frozenset[str] = frozenset(),
    ) -> tuple[TaskQueueSchemaStep, ...]:
        """The steps one migration run applies, in dependency order.

        Tables it creates, columns it adds, then the indexes (which are
        idempotent on every run). A migration that only adds a column therefore
        renders just that ``ALTER`` plus the index checks.

        ``created_tables`` names tables a current ``CREATE`` already created in
        this deployment pass. Their columns are the current declarations, which
        already include every column an ``add_columns`` entry names, so those
        ``ALTER`` steps are skipped: a fresh database never adds a column its
        create already has, while an upgrade from an older history still does.
        """
        steps: list[TaskQueueSchemaStep] = []
        for table in migration.tables:
            query = TaskQueueDDL.CREATE[table]
            steps.append(
                TaskQueueSchemaStep(
                    f"{SCHEMA_MODULE}.{query.__name__}",
                    cls._schema_parameter(schema),
                )
            )
        for table, column in migration.add_columns:
            if table in created_tables:
                continue
            steps.append(
                TaskQueueSchemaStep(
                    f"{SCHEMA_MODULE}.add_task_queue_column",
                    (("table", table), ("column", column)) + cls._schema_parameter(schema),
                )
            )
        return tuple(steps) + cls.index_steps(schema=schema)

    @classmethod
    def commands(cls, backend_module: str, *, schema: str | None = None) -> tuple[str, ...]:
        """The CLI lines for one backend's named-expression command."""
        return tuple(step.command(backend_module) for step in cls.steps(schema=schema))

    @classmethod
    def tables(cls) -> tuple[str, ...]:
        """The tables a deployment creates."""
        return (QUEUE_TABLE, HISTORY_TABLE)


class MigrationRows:
    """The columns of one applied-migration row, shared by both history twins."""

    @staticmethod
    def fields(migration: TaskQueueMigration, *, at: datetime | None = None) -> dict[str, Any]:
        """The row a history insertion writes."""
        moment = at if at is not None else datetime.now(timezone.utc)
        return {
            "version": migration.version,
            "name": migration.name,
            "applied_at": QueueTimes.stored(moment),
        }


class TaskQueueHistory:
    """The applied-migration rows, read and written through the record model.

    ``schema`` places the history record's queries in an application schema.
    When omitted the active :class:`TaskQueueSchemaScope` (for example the
    storage module's connection scope) supplies the target, and with neither
    ActiveRecord resolves through the connection's ``default_schema``.
    """

    def __init__(self, *, schema: str | None = None) -> None:
        self._schema = schema

    @property
    def schema(self) -> str | None:
        """The schema this history was declared for, if any."""
        return self._schema

    def applied_versions(self) -> set[int]:
        """Versions already recorded in this database's history table.

        A database that has never migrated has no history table; reading it
        answers "nothing applied" rather than failing, which is exactly what
        the migrator needs to plan its first run.
        """
        with TaskQueueSchemaScope.using(self._schema):
            try:
                rows: Any = TaskQueueMigrationRecord.query().all()
            except QueryError:
                return set()
            return {int(row.version) for row in rows}

    def pending(self) -> tuple[TaskQueueMigration, ...]:
        """Steps this database has not recorded yet."""
        return TaskQueueMigrations.pending(self.applied_versions())

    def record(self, migration: TaskQueueMigration, *, at: datetime | None = None) -> None:
        """Append one applied step to the history."""
        with TaskQueueSchemaScope.using(self._schema):
            record: Any = TaskQueueMigrationRecord(**MigrationRows.fields(migration, at=at))
            record.save()


class AsyncTaskQueueHistory:
    """The applied-migration rows, asynchronously; same methods as the sync twin."""

    def __init__(self, *, schema: str | None = None) -> None:
        self._schema = schema

    @property
    def schema(self) -> str | None:
        """The schema this history was declared for, if any."""
        return self._schema

    async def applied_versions(self) -> set[int]:
        """Versions already recorded in this database's history table.

        A database that has never migrated has no history table; reading it
        answers "nothing applied" rather than failing.
        """
        with TaskQueueSchemaScope.using(self._schema):
            try:
                rows: Any = await AsyncTaskQueueMigrationRecord.query().all()
            except QueryError:
                return set()
            return {int(row.version) for row in rows}

    async def pending(self) -> tuple[TaskQueueMigration, ...]:
        """Steps this database has not recorded yet."""
        return TaskQueueMigrations.pending(await self.applied_versions())

    async def record(self, migration: TaskQueueMigration, *, at: datetime | None = None) -> None:
        """Append one applied step to the history."""
        with TaskQueueSchemaScope.using(self._schema):
            record: Any = AsyncTaskQueueMigrationRecord(**MigrationRows.fields(migration, at=at))
            await record.save()


class TaskQueueMigrator:
    """Run the pending deployment steps, recording versions through ActiveRecord.

    The runner is the deployment seam: it receives one
    :class:`TaskQueueSchemaStep` and applies it -- the backend CLI in a
    deployment, the named-expression resolver in a test. This object decides
    order and bookkeeping only; it never renders or executes a statement.

    ``schema`` is passed to every deployment step and bound to the record twins
    while the history is read or written; when omitted, the history's own
    schema declaration is used.
    """

    def __init__(
        self,
        history: TaskQueueHistory,
        run_step: Callable[[TaskQueueSchemaStep], None],
        *,
        schema: str | None = None,
    ) -> None:
        self._history = history
        self._run_step = run_step
        self._schema = schema if schema is not None else history.schema

    @property
    def history(self) -> TaskQueueHistory:
        return self._history

    @property
    def schema(self) -> str | None:
        """The schema every step and history row of this run targets."""
        return self._schema

    def pending(self) -> tuple[TaskQueueMigration, ...]:
        """Steps this database has not recorded yet."""
        with TaskQueueSchemaScope.using(self._schema):
            return self._history.pending()

    def apply(
        self,
        migration: TaskQueueMigration,
        *,
        created_tables: frozenset[str] = frozenset(),
    ) -> None:
        """Apply one migration's steps, in order.

        ``created_tables`` names tables the current run already created; their
        columns already include anything ``add_columns`` would add.
        """
        with TaskQueueSchemaScope.using(self._schema):
            for step in TaskQueueDeployment.steps_for(
                migration, schema=self._schema, created_tables=created_tables
            ):
                self._run_step(step)

    def migrate(self) -> tuple[int, ...]:
        """Apply every pending migration in order; return the versions applied.

        A table created during this run comes from the current ``CREATE``
        declaration, so later ``add_columns`` steps for it are skipped: a fresh
        database never tries to add a column its create already has, while a
        database upgrading from an older history still receives the ``ALTER``.
        """
        applied_now: list[int] = []
        created: set[str] = set()
        with TaskQueueSchemaScope.using(self._schema):
            for migration in self.pending():
                self.apply(migration, created_tables=frozenset(created))
                created.update(migration.tables)
                self._history.record(migration)
                applied_now.append(migration.version)
        return tuple(applied_now)


class AsyncTaskQueueMigrator:
    """Run pending deployment steps asynchronously; same methods as the sync twin."""

    def __init__(
        self,
        history: AsyncTaskQueueHistory,
        run_step: Callable[[TaskQueueSchemaStep], Awaitable[None]],
        *,
        schema: str | None = None,
    ) -> None:
        self._history = history
        self._run_step = run_step
        self._schema = schema if schema is not None else history.schema

    @property
    def history(self) -> AsyncTaskQueueHistory:
        return self._history

    @property
    def schema(self) -> str | None:
        """The schema every step and history row of this run targets."""
        return self._schema

    async def pending(self) -> tuple[TaskQueueMigration, ...]:
        """Steps this database has not recorded yet."""
        with TaskQueueSchemaScope.using(self._schema):
            return await self._history.pending()

    async def apply(
        self,
        migration: TaskQueueMigration,
        *,
        created_tables: frozenset[str] = frozenset(),
    ) -> None:
        """Apply one migration's steps, in order."""
        with TaskQueueSchemaScope.using(self._schema):
            for step in TaskQueueDeployment.steps_for(
                migration, schema=self._schema, created_tables=created_tables
            ):
                await self._run_step(step)

    async def migrate(self) -> tuple[int, ...]:
        """Apply every pending migration in order; return the versions applied."""
        applied_now: list[int] = []
        created: set[str] = set()
        with TaskQueueSchemaScope.using(self._schema):
            for migration in await self.pending():
                await self.apply(migration, created_tables=frozenset(created))
                created.update(migration.tables)
                await self._history.record(migration)
                applied_now.append(migration.version)
        return tuple(applied_now)


__all__ = [
    "SCHEMA_MODULE",
    "AddedColumn",
    "AsyncTaskQueueHistory",
    "AsyncTaskQueueMigrator",
    "MigrationRows",
    "TaskQueueDeployment",
    "TaskQueueHistory",
    "TaskQueueMigration",
    "TaskQueueMigrations",
    "TaskQueueMigrator",
    "TaskQueueSchemaStep",
]
