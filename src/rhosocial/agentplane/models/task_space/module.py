# src/rhosocial/agentplane/task_space_storage/module.py

"""The storage seam for the task manager: one pool, one scope per call.

The module owns no SQL and no backend handle of its own. A deployment (or a
test) injects a connection source -- anything that hands out a scope and
publishes its backend on the activerecord context variable, such as
``rhosocial.activerecord``'s ``BackendPool``. Inside that scope the record
classes resolve the current connection, so every operation the manager makes
(queries, condition updates, transactions) runs on pooled connections without
this module ever touching a backend object.

Readiness is an ActiveRecord question too: :meth:`ping` asks the queue model for
one row. The schema itself is a deployment step, described by
:class:`~rhosocial.agentplane.task_space_storage.migrations.TaskQueueDeployment`
and applied by the backend's named-expression CLI.

**Schema target.** ``schema=`` names the schema the queue tables live in (for
example an application's ``nlq``). Every connection scope binds it to the queue
record twins through :class:`~.placement.TaskQueueSchemaScope`, so queries,
probes and manager writes qualify the tables with that schema; on a dialect with
no schema namespace (SQLite) the target is ignored and names stay unqualified.
Omitting it leaves the target unset and ActiveRecord resolves through the
connection's ``default_schema``.

The synchronous and asynchronous modules are twins with identical method names;
each wraps its own track's source and neither imports the other.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import (
    AbstractAsyncContextManager,
    AbstractContextManager,
    asynccontextmanager,
    contextmanager,
)
from typing import Any

from rhosocial.activerecord.backend.errors import QueryError
from rhosocial.activerecord.connection.pool import AsyncBackendPool, BackendPool, PoolConfig

from .impl.postgres.schema import TaskQueueTables
from .placement import TaskQueueSchemaScope
from .records import AsyncTaskRunQueueRecord, TaskRunQueueRecord

#: How long a caller waits for a pooled connection before failing.
DEFAULT_ACQUIRE_TIMEOUT_SECONDS = 30.0


class TaskQueueStorageModule:
    """The task-manager tables behind one injected synchronous connection source.

    ``owned`` records who closes the source: the module closes only a pool it
    built itself. A pool the container owns stays open -- the module uses the
    handle, the container manages its lifetime.
    """

    def __init__(self, source: Any, *, owned: bool = False, schema: str | None = None) -> None:
        self._source = source
        self._owned = owned
        self._schema = schema

    @classmethod
    def create(
        cls,
        backend_factory: Callable[[], Any],
        *,
        min_size: int = 1,
        max_size: int = 4,
        schema: str | None = None,
    ) -> TaskQueueStorageModule:
        """A module over a pool this process builds.

        Convenience for tests and single-process hosts. A deployment owns its
        pool (the container decides size, lifetime and credentials) and injects
        it into the module instead. ``schema`` places the queue tables in an
        application schema; omit it for the connection default.
        """
        source = BackendPool.create(
            PoolConfig(min_size=min_size, max_size=max_size, backend_factory=backend_factory)
        )
        return cls(source, owned=True, schema=schema)

    @property
    def source(self) -> Any:
        """The injected connection source (read-only use)."""
        return self._source

    @property
    def schema(self) -> str | None:
        """The schema target bound to each connection scope, if any."""
        return self._schema

    @contextmanager
    def connection(self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS) -> Any:
        """One pooled scope; record classes read the backend and schema it binds."""
        with TaskQueueSchemaScope.using(self._schema):
            scope: AbstractContextManager[Any] = self._source.connection(timeout)
            with scope as backend:
                yield backend

    def ping(self, timeout_seconds: float = 2.0) -> bool:
        """Answer readiness with one ActiveRecord round trip."""
        try:
            self.probe()
        except Exception:  # noqa: BLE001 - readiness is a boolean, never a stack trace
            return False
        return True

    def probe(self) -> None:
        """One queue read; raises when the database or the table is unusable."""
        with self.connection():
            query: Any = TaskRunQueueRecord.query().limit(1)
            query.all()

    def missing_tables(self) -> tuple[str, ...]:
        """The tables a deployment has not created yet, asked through the models.

        A failed probe means "not ready" rather than "absent": an absent table,
        a lost connection and a permission refusal all answer the same way, and
        every one of them needs the same response -- run the deployment step.
        """
        missing: list[str] = []
        with self.connection():
            for model in TaskQueueTables.MODELS:
                try:
                    query: Any = model.query().limit(1)
                    query.all()
                except QueryError:
                    missing.append(model.table_name())
        return tuple(missing)

    def close(self) -> None:
        """Close the source when this module built it; an injected pool stays open."""
        if not self._owned:
            return
        closer = getattr(self._source, "close", None)
        if callable(closer):
            closer()


class AsyncTaskQueueStorageModule:
    """The task-manager tables behind one injected asynchronous connection source.

    ``owned`` records who closes the source: the module closes only a pool it
    built itself; a container-owned pool stays open.
    """

    def __init__(self, source: Any, *, owned: bool = False, schema: str | None = None) -> None:
        self._source = source
        self._owned = owned
        self._schema = schema

    @classmethod
    async def create(
        cls,
        backend_factory: Callable[[], Any],
        *,
        min_size: int = 1,
        max_size: int = 4,
        schema: str | None = None,
    ) -> AsyncTaskQueueStorageModule:
        """A module over a pool this process builds.

        Convenience for tests and single-process hosts; a deployment injects
        the pool its container owns. ``schema`` places the queue tables in an
        application schema; omit it for the connection default.
        """
        source = await AsyncBackendPool.create(
            PoolConfig(min_size=min_size, max_size=max_size, backend_factory=backend_factory)
        )
        return cls(source, owned=True, schema=schema)

    @property
    def source(self) -> Any:
        """The injected connection source (read-only use)."""
        return self._source

    @property
    def schema(self) -> str | None:
        """The schema target bound to each connection scope, if any."""
        return self._schema

    @asynccontextmanager
    async def connection(self, timeout: float = DEFAULT_ACQUIRE_TIMEOUT_SECONDS) -> Any:
        """One pooled scope; record classes read the backend and schema it binds."""
        with TaskQueueSchemaScope.using(self._schema):
            scope: AbstractAsyncContextManager[Any] = self._source.connection(timeout)
            async with scope as backend:
                yield backend

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        """Answer readiness with one bounded ActiveRecord round trip."""
        try:
            await asyncio.wait_for(self.probe(), timeout_seconds)
        except Exception:  # noqa: BLE001 - readiness is a boolean, never a stack trace
            return False
        return True

    async def probe(self) -> None:
        """One queue read; raises when the database or the table is unusable."""
        async with self.connection():
            query: Any = AsyncTaskRunQueueRecord.query().limit(1)
            await query.all()

    async def missing_tables(self) -> tuple[str, ...]:
        """The tables a deployment has not created yet, asked through the models."""
        missing: list[str] = []
        async with self.connection():
            for model in TaskQueueTables.ASYNC_MODELS:
                try:
                    query: Any = model.query().limit(1)
                    await query.all()
                except QueryError:
                    missing.append(model.table_name())
        return tuple(missing)

    async def close(self) -> None:
        """Close the source when this module built it; an injected pool stays open."""
        if not self._owned:
            return
        closer = getattr(self._source, "close", None)
        if callable(closer):
            await closer()


__all__ = [
    "AsyncTaskQueueStorageModule",
    "DEFAULT_ACQUIRE_TIMEOUT_SECONDS",
    "TaskQueueStorageModule",
]
