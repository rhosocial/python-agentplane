# src/rhosocial/agentplane/models/task_space/impl/postgres/__init__.py

"""The PostgreSQL declarations of the task-space storage.

``schema`` owns the DDL named queries and ``migration`` owns the ordered steps
plus the version history; the records, manager and storage module they serve are
dialect-neutral and live two levels up. A second database is a sibling package
here and reuses those neutral pieces.
"""

from .migration import (
    SCHEMA_MODULE,
    AsyncTaskQueueHistory,
    AsyncTaskQueueMigrator,
    MigrationRows,
    TaskQueueDeployment,
    TaskQueueHistory,
    TaskQueueMigration,
    TaskQueueMigrations,
    TaskQueueMigrator,
    TaskQueueSchemaStep,
)
from .schema import (
    DEFAULT_ANNOTATIONS_TEXT,
    HISTORY_TABLE,
    QUEUE_TABLE,
    TaskQueueColumns,
    TaskQueueDDL,
    TaskQueueStatements,
    TaskQueueTables,
    add_task_queue_column,
    create_task_queue_index,
    drop_task_queue_table,
)

__all__ = [
    "DEFAULT_ANNOTATIONS_TEXT",
    "HISTORY_TABLE",
    "SCHEMA_MODULE",
    "QUEUE_TABLE",
    "AsyncTaskQueueHistory",
    "AsyncTaskQueueMigrator",
    "MigrationRows",
    "TaskQueueColumns",
    "TaskQueueDDL",
    "TaskQueueDeployment",
    "TaskQueueHistory",
    "TaskQueueMigration",
    "TaskQueueMigrations",
    "TaskQueueMigrator",
    "TaskQueueSchemaStep",
    "TaskQueueStatements",
    "TaskQueueTables",
    "add_task_queue_column",
    "create_task_queue_index",
    "drop_task_queue_table",
]
