# tests/task_space/test_declarations.py
"""The task-space storage declarations: no database, no server, no state.

These tests render the named queries, pin the columns to the record models, read
the deployment plan and check that the two tracks stay paired. They touch no
connection, so the group's database fixtures and the CI service container are
not involved in what they prove.
"""

from __future__ import annotations

import inspect

from rhosocial.activerecord.backend.impl.postgres.dialect import PostgresDialect

from rhosocial.agentplane.task_space_storage import (
    SCHEMA_MODULE,
    AsyncDatabaseTaskManager,
    DatabaseTaskManager,
    TaskQueueDDL,
    TaskQueueDeployment,
    TaskQueueMigration,
    TaskQueueStatements,
    TaskQueueTables,
)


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
        version=2,
        name="one more column",
        add_columns=(("task_run_queue", "worker_id"),),
    )
    steps = TaskQueueDeployment.steps_for(later_migration)
    assert steps[0].expression.endswith(".add_task_queue_column")
    assert steps[0].parameters == (("table", "task_run_queue"), ("column", "worker_id"))
    assert steps[1:] == TaskQueueDeployment.index_steps()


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
