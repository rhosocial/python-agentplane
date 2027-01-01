# tests/task_space/test_declarations.py
"""The task-space storage declarations: no database, no server, no state.

These tests render the named queries, pin the columns to the record models, read
the deployment plan and check that the two tracks stay paired. They touch no
connection, so the group's database fixtures and the CI service container are
not involved in what they prove.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from rhosocial.activerecord.backend.expression.statements import CreateTableStatement
from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.activerecord.backend.impl.sqlite.backend import SQLiteBackend
from rhosocial.activerecord.backend.impl.sqlite.config import SQLiteInMemoryConfig
from rhosocial.activerecord.backend.impl.sqlite.dialect import SQLiteDialect
from rhosocial.activerecord.backend.named_expression import NamedExpressionResolver
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

from rhosocial.agentplane.models.task_space import (
    SCHEMA_MODULE,
    AsyncDatabaseTaskManager,
    AsyncTaskQueueMigrationRecord,
    AsyncTaskRunQueueRecord,
    DatabaseTaskManager,
    QueueRows,
    QueueTimes,
    TaskQueueDDL,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigration,
    TaskQueueMigrationRecord,
    TaskQueueMigrations,
    TaskQueueMigrator,
    TaskQueueStatements,
    TaskQueueStorageModule,
    TaskQueueTables,
    TaskRunQueueRecord,
)
from rhosocial.agentplane.task_space import (
    TaskEnqueueRequest,
    TaskQueueEntry,
    TaskQueueState,
    TaskRunAnnotations,
)

T0 = datetime(2026, 2, 1, tzinfo=timezone.utc)


def postgres_dialect() -> PostgresDialect:
    """A ready PostgreSQL dialect; rendering needs no live connection."""
    return PostgresDialect()


def test_named_queries_render_without_a_database() -> None:
    """Named queries are values: every statement renders before anything executes."""
    dialect = postgres_dialect()
    creates = TaskQueueStatements.tables(dialect)
    assert tuple(statement.table.name for statement in creates) == TaskQueueTables.table_names()
    for statement in creates:
        sql, _params = statement.to_sql()
        assert sql.startswith("CREATE TABLE IF NOT EXISTS")
        assert f'"{statement.table.name}"' in sql
    indexes = TaskQueueStatements.indexes(dialect)
    assert len(indexes) == len(TaskQueueTables.INDEXES)
    assert {statement.table.name for statement in indexes} == {
        table for table, _name, _columns in TaskQueueTables.INDEXES
    }
    assert len({statement.index.name for statement in indexes}) == len(TaskQueueTables.INDEXES)
    unique = {(table, name) for table, name, _columns in TaskQueueTables.UNIQUE_INDEXES}
    for statement in indexes:
        key = (statement.table.name, statement.index.name)
        assert statement.unique == (key in unique)
        assert statement.if_not_exists is True


def test_named_queries_cover_every_declared_field() -> None:
    """The columns are written by hand, so the two sets must still agree."""
    assert TaskQueueDDL.guard_model_fields(postgres_dialect()) == ()


def test_the_deployment_names_every_declared_expression() -> None:
    """A deployment runs the tables and then the indexes, through the backend CLI."""
    steps = TaskQueueDeployment.steps()
    tables = TaskQueueDeployment.table_steps()
    indexes = TaskQueueDeployment.index_steps()
    assert len(tables) == len(TaskQueueTables.table_names())
    assert len(indexes) == len(TaskQueueTables.INDEXES)
    assert steps == tables + indexes
    for step in steps:
        assert step.expression.startswith(f"{SCHEMA_MODULE}.")
        assert step.command("rhosocial.activerecord.backend.impl.postgres").startswith(
            "python -m rhosocial.activerecord.backend.impl.postgres named-expression "
        )
    assert TaskQueueDeployment.tables() == tuple(TaskQueueTables.table_names())
    commands = TaskQueueDeployment.commands("rhosocial.activerecord.backend.impl.postgres")
    assert len(commands) == len(steps)
    assert all("--param table=" in command for command in commands[len(tables) :])


def test_a_later_column_migration_renders_only_its_alter() -> None:
    """A later migration adds columns; its steps say so without repeating tables."""
    later_migration = TaskQueueMigration(
        version=TaskQueueMigrations.latest_version() + 1,
        name="one more column",
        add_columns=(("task_run_queue", "worker_id"),),
    )
    steps = TaskQueueDeployment.steps_for(later_migration)
    assert steps[0].expression.endswith(".add_task_queue_column")
    assert steps[0].parameters == (("table", "task_run_queue"), ("column", "worker_id"))
    assert steps[1:] == TaskQueueDeployment.index_steps()


def test_the_annotations_column_arrives_in_one_declared_step() -> None:
    """The application-annotation column is migration 2, and it renders as an ALTER."""
    assert TaskQueueMigrations.latest_version() == 2
    second = TaskQueueMigrations.versioned(2)
    assert second.add_columns == (("task_run_queue", "annotations"),)
    steps = TaskQueueDeployment.steps_for(second)
    assert steps[0].parameters == (("table", "task_run_queue"), ("column", "annotations"))
    assert steps[0].expression == f"{SCHEMA_MODULE}.add_task_queue_column"
    assert steps[1:] == TaskQueueDeployment.index_steps()

    dialect = postgres_dialect()
    statement = (
        NamedExpressionResolver(steps[0].expression)
        .load()
        .execute(dialect, dict(steps[0].parameters))
    )
    sql, params = statement.to_sql()
    assert sql.startswith('ALTER TABLE "task_run_queue" ADD COLUMN "annotations" TEXT')
    assert "NOT NULL" in sql
    assert params == ()

    # The column a fresh database creates and the column a migration adds are
    # the same declaration, so they cannot drift.
    created = TaskQueueDDL.create_statement(dialect, "task_run_queue")
    created_sql, _created_params = created.to_sql()
    assert "annotations" in {column.name for column in created.columns}
    assert "DEFAULT '{}' NOT NULL" in created_sql
    assert "DEFAULT '{}' NOT NULL" in sql


def test_every_declared_migration_renders_cleanly() -> None:
    """A deployment's whole step list resolves and renders before anything runs."""
    dialect = postgres_dialect()
    for migration in TaskQueueMigrations.MIGRATIONS:
        for step in TaskQueueDeployment.steps_for(migration):
            statement = (
                NamedExpressionResolver(step.expression)
                .load()
                .execute(dialect, dict(step.parameters))
            )
            sql, _params = statement.to_sql()
            assert sql, f"{step.expression} rendered nothing"
            assert sql.split(" ", 1)[0] in {"CREATE", "ALTER", "DROP"}


def test_a_queue_row_carries_the_run_annotations_as_text() -> None:
    """The record keeps the canonical text; the typed view reads it back."""
    annotations = TaskRunAnnotations(values={"project": "nlq", "attempt": 2})
    request = TaskEnqueueRequest(
        run_id=uuid4(),
        agent_id="agent-1",
        now=T0,
        annotations=annotations,
    )
    fields = QueueRows.enqueue_fields(request)
    assert fields["annotations"] == annotations.as_text()
    assert fields["annotations"] == '{"attempt":2,"project":"nlq"}'

    class Row:
        """A stored row as the record hands it back (attributes only, no table)."""

        run_id = fields["run_id"]
        agent_id = fields["agent_id"]
        state = fields["state"]
        priority = fields["priority"]
        attempts = fields["attempts"]
        max_attempts = fields["max_attempts"]
        available_at = fields["available_at"]
        lease_token = fields["lease_token"]
        worker_id = fields["worker_id"]
        claimed_at = fields["claimed_at"]
        lease_until = fields["lease_until"]
        last_error = fields["last_error"]
        annotations = fields["annotations"]
        created_at = fields["created_at"]
        updated_at = fields["updated_at"]
        finished_at = fields["finished_at"]
        id = 1

    entry: TaskQueueEntry = QueueRows.entry(Row())
    assert entry.annotations == annotations
    assert entry.state is TaskQueueState.QUEUED

    # A row written before the column existed reads as the empty container.
    Row.annotations = ""
    assert QueueRows.entry(Row()).annotations == TaskRunAnnotations()


def test_schema_target_qualifies_every_rendered_statement() -> None:
    """A schema target reaches tables, indexes, drops and alters through the typed API."""
    dialect = PostgresDialect(version=(18, 0, 0))
    creates = TaskQueueStatements.tables(dialect, schema="nlq")
    assert tuple(statement.table.name for statement in creates) == TaskQueueTables.table_names()
    rendered = {statement.table.name: statement.to_sql()[0] for statement in creates}
    assert '"nlq"."task_run_queue"' in rendered["task_run_queue"]
    assert '"nlq"."task_queue_migrations"' in rendered["task_queue_migrations"]

    indexes = TaskQueueStatements.indexes(dialect, schema="nlq")
    assert len(indexes) == len(TaskQueueTables.INDEXES)
    for statement in indexes:
        assert statement.index.schema_name == "nlq"
        assert statement.table.schema_name == "nlq"
        sql, _params = statement.to_sql()
        assert f'"nlq"."{statement.table.name}"' in sql
        # PostgreSQL refuses a qualified index name in CREATE INDEX: the
        # declaration carries the schema, the formatter keeps the name bare.
        assert f'"nlq"."{statement.index.name}"' not in sql
        assert f'"{statement.index.name}"' in sql

    drop = TaskQueueDDL.drop_statement(dialect, "task_run_queue", schema="nlq")
    assert drop.to_sql()[0].startswith('DROP TABLE IF EXISTS "nlq"."task_run_queue"')
    alter = TaskQueueDDL.add_column_statement(
        dialect, "task_run_queue", "annotations", schema="nlq"
    )
    assert alter.to_sql()[0].startswith(
        'ALTER TABLE "nlq"."task_run_queue" ADD COLUMN "annotations"'
    )


def test_schema_target_stays_unqualified_on_a_dialect_without_namespaces() -> None:
    """SQLite has no schema namespace, so the same declarations render bare names."""
    dialect = SQLiteDialect()
    for statement in TaskQueueStatements.all(dialect, schema="nlq"):
        sql, _params = statement.to_sql()
        assert '"nlq"' not in sql
        assert statement.table.schema_name is None
    assert (
        '"nlq"'
        not in TaskQueueDDL.drop_statement(dialect, "task_run_queue", schema="nlq").to_sql()[0]
    )
    assert (
        '"nlq"'
        not in TaskQueueDDL.add_column_statement(
            dialect, "task_run_queue", "annotations", schema="nlq"
        ).to_sql()[0]
    )


def test_the_deployment_carries_the_schema_target_in_every_step() -> None:
    """Schema is named once per deployment, not per statement, and travels as a parameter."""
    steps = TaskQueueDeployment.steps(schema="nlq")
    assert steps == TaskQueueDeployment.table_steps(schema="nlq") + (
        TaskQueueDeployment.index_steps(schema="nlq")
    )
    for step in steps:
        assert ("schema", "nlq") in step.parameters
    assert TaskQueueDeployment.table_steps(schema="nlq")[0].parameters == (("schema", "nlq"),)
    assert TaskQueueDeployment.index_steps(schema="nlq")[0].parameters[-1] == ("schema", "nlq")
    assert all(
        "--param schema=nlq" in command
        for command in TaskQueueDeployment.commands(
            "rhosocial.activerecord.backend.impl.postgres", schema="nlq"
        )
    )
    later = TaskQueueMigration(
        version=TaskQueueMigrations.latest_version() + 1,
        name="one more column",
        add_columns=(("task_run_queue", "worker_id"),),
    )
    assert TaskQueueDeployment.steps_for(later, schema="nlq")[0].parameters == (
        ("table", "task_run_queue"),
        ("column", "worker_id"),
        ("schema", "nlq"),
    )


class _SchemaCapableFakeBackend:
    """A backend-shaped stub carrying a schema-capable dialect and a default schema."""

    def __init__(self, dialect: Any, default_schema: str | None = None) -> None:
        self.dialect = dialect
        self._default_schema = default_schema

    def get_default_schema(self) -> str | None:
        return self._default_schema


class _FakeSource:
    """A connection source that hands out one backend and nothing else."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    @contextmanager
    def connection(self, timeout: float | None = None) -> Iterator[Any]:
        yield self._backend


@contextmanager
def _models_on(backend: Any) -> Iterator[None]:
    """Bind every queue record twin to *backend* for one test, then reset."""
    models = (
        TaskRunQueueRecord,
        TaskQueueMigrationRecord,
        AsyncTaskRunQueueRecord,
        AsyncTaskQueueMigrationRecord,
    )
    previous = {model: model.__backend__ for model in models}
    for model in models:
        model.__backend__ = backend
    try:
        yield
    finally:
        for model, old in previous.items():
            model.__backend__ = old


def test_record_twins_carry_the_schema_target_and_fall_back_to_default_schema() -> None:
    """schema_name() reads the module's schema scope; with none, default_schema wins."""
    postgres = _SchemaCapableFakeBackend(PostgresDialect(version=(18, 0, 0)))
    module = TaskQueueStorageModule(_FakeSource(postgres), schema="nlq")
    with _models_on(postgres), module.connection():
        assert TaskRunQueueRecord.schema_name() == "nlq"
        assert TaskRunQueueRecord.effective_schema_name() == "nlq"
        assert TaskQueueMigrationRecord.schema_name() == "nlq"
        assert AsyncTaskRunQueueRecord.schema_name() == "nlq"
        assert AsyncTaskQueueMigrationRecord.schema_name() == "nlq"

    defaulted = _SchemaCapableFakeBackend(
        PostgresDialect(version=(18, 0, 0)), default_schema="application"
    )
    plain = TaskQueueStorageModule(_FakeSource(defaulted))
    with _models_on(defaulted), plain.connection():
        assert TaskRunQueueRecord.schema_name() is None
        assert TaskRunQueueRecord.effective_schema_name() == "application"

    sqlite = _SchemaCapableFakeBackend(SQLiteDialect())
    on_sqlite = TaskQueueStorageModule(_FakeSource(sqlite), schema="nlq")
    with _models_on(sqlite), on_sqlite.connection():
        assert TaskRunQueueRecord.schema_name() is None
        assert TaskRunQueueRecord.effective_schema_name() is None


class _FakeMigrationHistory:
    """A history in memory, so a deployment run can be rendered without a database."""

    schema = None

    def __init__(self) -> None:
        self.applied: set[int] = set()

    def pending(self) -> tuple[TaskQueueMigration, ...]:
        return TaskQueueMigrations.pending(self.applied)

    def record(self, migration: TaskQueueMigration) -> None:
        self.applied.add(migration.version)


def test_a_fresh_schema_targeted_migration_never_adds_a_created_column() -> None:
    """From empty, all migrations render with the schema and no redundant ALTER."""
    dialect = PostgresDialect(version=(18, 0, 0))
    history = _FakeMigrationHistory()
    executed: list[tuple[str, tuple[tuple[str, object], ...], str]] = []

    def run(step: Any) -> None:
        statement = (
            NamedExpressionResolver(step.expression).load().execute(dialect, dict(step.parameters))
        )
        sql, _params = statement.to_sql()
        executed.append((step.expression, step.parameters, sql))

    applied = TaskQueueMigrator(history, run, schema="nlq").migrate()
    assert applied == tuple(m.version for m in TaskQueueMigrations.MIGRATIONS)
    assert history.applied == set(applied)
    assert not any(expression.endswith(".add_task_queue_column") for expression, _, _ in executed)
    for _expression, parameters, sql in executed:
        assert ("schema", "nlq") in parameters
        assert '"nlq"."task_run_queue"' in sql or '"nlq"."task_queue_migrations"' in sql

    # Every column a later migration adds is part of the table's current CREATE,
    # so a fresh database has it from the start; only an older database alters.
    for migration in TaskQueueMigrations.MIGRATIONS:
        for table, column in migration.add_columns:
            created = TaskQueueDDL.create_statement(dialect, table)
            assert column in {definition.name for definition in created.columns}


def _configure_sqlite() -> SQLiteBackend:
    TaskQueueMigrationRecord.configure(SQLiteInMemoryConfig(), SQLiteBackend)
    backend = TaskQueueMigrationRecord.backend()
    assert isinstance(backend, SQLiteBackend)
    return backend


def _sqlite_runner(backend: SQLiteBackend) -> Any:
    executed: list[tuple[str, str]] = []

    def run(step: Any) -> None:
        statement = (
            NamedExpressionResolver(step.expression)
            .load()
            .execute(backend.dialect, dict(step.parameters))
        )
        sql, params = statement.to_sql()
        backend.execute(sql, params, options=ExecutionOptions(stmt_type=StatementType.DDL))
        executed.append((step.expression, sql))

    return run, executed


def test_a_fresh_sqlite_database_migrates_from_empty() -> None:
    """The real SQLite twin creates the current table and never re-adds annotations."""
    backend = _configure_sqlite()
    try:
        run, executed = _sqlite_runner(backend)
        history = TaskQueueHistory()
        applied = TaskQueueMigrator(history, run).migrate()
        assert applied == tuple(m.version for m in TaskQueueMigrations.MIGRATIONS)
        assert history.applied_versions() == set(applied)
        assert not any("ADD COLUMN" in sql for _expression, sql in executed)
        backend.introspector.clear_cache()
        columns = {column.name for column in backend.introspector.list_columns("task_run_queue")}
        assert "annotations" in columns
    finally:
        TaskQueueMigrationRecord.__backend__ = None


def test_a_v1_sqlite_database_upgrades_by_adding_the_annotations_column() -> None:
    """A pre-annotations table keeps working: only the missing column is added."""
    backend = _configure_sqlite()
    try:
        dialect = backend.dialect
        options = ExecutionOptions(stmt_type=StatementType.DDL)
        current = TaskQueueDDL.create_statement(dialect, "task_run_queue")
        old_table = CreateTableStatement(
            dialect,
            current.table,
            [column for column in current.columns if column.name != "annotations"],
            if_not_exists=False,
        )
        sql, params = old_table.to_sql()
        backend.execute(sql, params, options=options)
        history_ddl = TaskQueueDDL.create_statement(dialect, "task_queue_migrations")
        sql, params = history_ddl.to_sql()
        backend.execute(sql, params, options=options)
        TaskQueueMigrationRecord(
            version=1,
            name=TaskQueueMigrations.versioned(1).name,
            applied_at=T0.replace(tzinfo=None),
        ).save()

        run, executed = _sqlite_runner(backend)
        history = TaskQueueHistory()
        assert [migration.version for migration in history.pending()] == [2]
        assert TaskQueueMigrator(history, run).migrate() == (2,)
        assert history.applied_versions() == {1, 2}
        alters = [
            (expression, sql)
            for expression, sql in executed
            if expression.endswith(".add_task_queue_column")
        ]
        assert len(alters) == 1
        assert alters[0][0].endswith(".add_task_queue_column")
        assert alters[0][1].startswith('ALTER TABLE "task_run_queue" ADD COLUMN "annotations"')
        backend.introspector.clear_cache()
        columns = {column.name for column in backend.introspector.list_columns("task_run_queue")}
        assert "annotations" in columns
    finally:
        TaskQueueMigrationRecord.__backend__ = None


def test_stored_queue_instants_are_millisecond_precision() -> None:
    """A claim's claimed_at and updated_at are the same stored instant.

    The queue tables keep created_at/updated_at/available_at in milliseconds;
    a caller's clock carries microseconds. Storing both at the tables' precision
    keeps a lease from reading back a few microseconds after the update that
    granted it (refused by TaskQueueEntry on PostgreSQL).
    """
    moment = datetime(2027, 1, 1, 8, 53, 56, 650_999, tzinfo=timezone.utc)
    stored = QueueTimes.stored(moment)
    assert stored == datetime(2027, 1, 1, 8, 53, 56, 650_000)
    assert stored.tzinfo is None
    assert stored.microsecond % 1_000 == 0
    shifted = moment.astimezone(timezone.utc)
    assert QueueTimes.stored(shifted) == stored
    lease_end = QueueTimes.stored(moment + timedelta(seconds=10))
    assert lease_end == datetime(2027, 1, 1, 8, 54, 6, 650_000)


def test_the_manager_tracks_are_paired() -> None:
    """The sync and async managers are twins with identical public methods."""
    sync_api = {
        name: "async" if inspect.iscoroutinefunction(value) else "sync"
        for name, value in DatabaseTaskManager.__dict__.items()
        if not name.startswith("_") and inspect.isfunction(value)
    }
    async_api = {
        name: "async" if inspect.iscoroutinefunction(value) else "sync"
        for name, value in AsyncDatabaseTaskManager.__dict__.items()
        if not name.startswith("_") and inspect.isfunction(value)
    }
    assert sync_api.keys() == async_api.keys()
    for name, kind in sync_api.items():
        assert kind == "sync", f"DatabaseTaskManager.{name} must be def"
        assert async_api[name] == "async", f"AsyncDatabaseTaskManager.{name} must be async def"
