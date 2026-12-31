# tests/task_space/test_declarations.py
"""The task-space storage declarations: no database, no server, no state.

These tests render the named queries, pin the columns to the record models, read
the deployment plan and check that the two tracks stay paired. They touch no
connection, so the group's database fixtures and the CI service container are
not involved in what they prove.
"""

from __future__ import annotations

import inspect
from datetime import datetime, timezone
from uuid import uuid4

from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect
from rhosocial.activerecord.backend.named_expression import NamedExpressionResolver

from rhosocial.agentplane.models.task_space import (
    SCHEMA_MODULE,
    AsyncDatabaseTaskManager,
    DatabaseTaskManager,
    QueueRows,
    TaskQueueDDL,
    TaskQueueDeployment,
    TaskQueueMigration,
    TaskQueueMigrations,
    TaskQueueStatements,
    TaskQueueTables,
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
