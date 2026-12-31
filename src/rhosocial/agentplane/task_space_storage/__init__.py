# src/rhosocial/agentplane/task_space_storage/__init__.py

"""Optional database persistence for the task manager (PostgreSQL today).

The task-space contracts in :mod:`rhosocial.agentplane.task_space` stay
dependency-free: they describe what a queue must do, not where it lives. This
package is the framework's database-facing half, delivered as an optional extra
(``agentplane[task-space-storage]``) because it needs an ORM and a driver, and
because an application may prefer its own store.

Two planes, deliberately kept apart:

* **Runtime is ActiveRecord only.** Records are ``ActiveRecord`` models; the
  manager reads with ActiveQuery, writes with the model's typed ``update_all``
  and runs inside ``Model.transaction()``. No statement text, no backend handle.
* **Schema is a deployment step.** Tables and indexes are dialect-first named
  queries; a deployment runs them through the backend's ``named-expression``
  CLI, and records applied versions through the history model.

Each database lives in its own ``impl`` subpackage and owns its records, named
queries, migration list, storage module and manager. PostgreSQL is the one
implemented today (:mod:`rhosocial.agentplane.task_space_storage.impl.postgres`);
this facade re-exports it so a caller does not have to name the backend it
uses::

    from rhosocial.agentplane.task_space_storage import (
        DatabaseTaskManager, TaskQueueStorageModule,
    )

    storage = TaskQueueStorageModule(container.backend("task-queue"))  # injected pool
    manager = DatabaseTaskManager(storage)

Adding a second database is a sibling under ``impl``, not an edit of this file.
"""

from __future__ import annotations

from .impl.postgres import (
    HISTORY_TABLE,
    PORT_ERRORS,
    QUEUE_TABLE,
    SCHEMA_MODULE,
    AsyncDatabaseTaskManager,
    AsyncTaskQueueHistory,
    AsyncTaskQueueMigrationRecord,
    AsyncTaskQueueMigrator,
    AsyncTaskQueueStorageModule,
    AsyncTaskRunQueueRecord,
    DatabaseTaskManager,
    QueueRows,
    QueueTimes,
    QueueUpdates,
    TaskQueueColumns,
    TaskQueueDDL,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigration,
    TaskQueueMigrationRecord,
    TaskQueueMigrations,
    TaskQueueMigrator,
    TaskQueueSchemaStep,
    TaskQueueStatements,
    TaskQueueStorageModule,
    TaskQueueTables,
    TaskRunQueueRecord,
)

__all__ = [
    "HISTORY_TABLE",
    "PORT_ERRORS",
    "QUEUE_TABLE",
    "SCHEMA_MODULE",
    "AsyncDatabaseTaskManager",
    "AsyncTaskQueueHistory",
    "AsyncTaskQueueMigrationRecord",
    "AsyncTaskQueueMigrator",
    "AsyncTaskQueueStorageModule",
    "AsyncTaskRunQueueRecord",
    "DatabaseTaskManager",
    "QueueRows",
    "QueueTimes",
    "QueueUpdates",
    "TaskQueueColumns",
    "TaskQueueDDL",
    "TaskQueueDeployment",
    "TaskQueueHistory",
    "TaskQueueMigration",
    "TaskQueueMigrationRecord",
    "TaskQueueMigrations",
    "TaskQueueMigrator",
    "TaskQueueSchemaStep",
    "TaskQueueStatements",
    "TaskQueueStorageModule",
    "TaskQueueTables",
    "TaskRunQueueRecord",
]
