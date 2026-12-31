# tests/unit/task_queue_schema.py

"""Provision the task-queue tables the way a deployment does.

Schema creation is a deployment step, not a runtime one: the named queries in
``rhosocial.agentplane.task_space_storage.schema`` are resolved through the
library's named-expression resolver and the typed statement is executed. Tests
reuse exactly those declarations, so the schema is spelled once -- the same
route the backend CLI takes, minus the argument parsing. The resolver + execute
pair is what :class:`TaskQueueMigrator` receives as its step runner.
"""

from __future__ import annotations

from typing import Any

from rhosocial.activerecord.backend.named_expression import NamedExpressionResolver
from rhosocial.activerecord.backend.options import ExecutionOptions
from rhosocial.activerecord.backend.schema import StatementType

from rhosocial.agentplane.task_space_storage import TaskQueueSchemaStep


class QueuedSchema:
    """Render one deployment step on the synchronous track."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    @property
    def backend(self) -> Any:
        return self._backend

    def apply(self, step: TaskQueueSchemaStep) -> None:
        """Resolve the step's named query and execute the typed statement."""
        expression = (
            NamedExpressionResolver(step.expression)
            .load()
            .execute(self._backend.dialect, dict(step.parameters))
        )
        sql, params = expression.to_sql()
        self._backend.execute(sql, params, options=ExecutionOptions(stmt_type=StatementType.DDL))


class AsyncQueuedSchema:
    """Render one deployment step on the asynchronous track."""

    def __init__(self, backend: Any) -> None:
        self._backend = backend

    @property
    def backend(self) -> Any:
        return self._backend

    async def apply(self, step: TaskQueueSchemaStep) -> None:
        """Resolve the step's named query and execute the typed statement."""
        expression = (
            NamedExpressionResolver(step.expression)
            .load()
            .execute(self._backend.dialect, dict(step.parameters))
        )
        sql, params = expression.to_sql()
        await self._backend.execute(
            sql, params, options=ExecutionOptions(stmt_type=StatementType.DDL)
        )
