# src/rhosocial/agentplane/task_space_storage/__init__.py

"""Optional database persistence for the task manager.

The task-space contracts in :mod:`rhosocial.agentplane.task_space` stay
dependency-free: they describe what a queue must do, not where it lives. This
package is the framework's simple implementation of that, delivered as an
optional extra (``agentplane[task-space-storage]``) because it needs an ORM and
a database driver, and because an application may prefer its own store, another
database, or extra columns.

Two planes, deliberately kept apart:

* **Runtime is ActiveRecord only.** Records are declared as ``ActiveRecord``
  models (:mod:`records`); the manager (:mod:`manager`) reads with ActiveQuery,
  writes with the model's typed ``update_all`` and runs inside
  ``Model.transaction()``. No statement text, no backend handle.
* **Schema is a deployment step.** Tables and indexes are dialect-first named
  queries (:mod:`schema`); a deployment runs them through the backend's own
  ``named-expression`` CLI, and records applied versions through the history
  model (:mod:`migrations`).

Typical wiring::

    from rhosocial.agentplane.task_space_storage import (
        DatabaseTaskManager, TaskQueueStorageModule,
    )

    storage = TaskQueueStorageModule(container.backend("task-queue"))  # injected pool
    manager = DatabaseTaskManager(storage)

Each track is a twin with identical method names, and neither imports the other.
"""

from __future__ import annotations

from .manager import (
    PORT_ERRORS,
    AsyncDatabaseTaskManager,
    DatabaseTaskManager,
    QueueRows,
    QueueUpdates,
)
from .migrations import (
    SCHEMA_MODULE,
    AsyncTaskQueueHistory,
    AsyncTaskQueueMigrator,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigration,
    TaskQueueMigrations,
    TaskQueueMigrator,
    TaskQueueSchemaStep,
)
from .module import AsyncTaskQueueStorageModule, TaskQueueStorageModule
from .records import (
    AsyncTaskQueueMigrationRecord,
    AsyncTaskRunQueueRecord,
    QueueTimes,
    TaskQueueMigrationRecord,
    TaskRunQueueRecord,
)
from .schema import (
    HISTORY_TABLE,
    QUEUE_TABLE,
    TaskQueueColumns,
    TaskQueueDDL,
    TaskQueueStatements,
    TaskQueueTables,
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
    "QueueUpdates",
    "QueueTimes",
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
