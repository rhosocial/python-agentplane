# apps/console/src/rhosocial/agentplane_console/database.py

"""The console's one database, assembled through the framework's root.

The console reads the identity database the identity application owns, so it
does not open a bare backend per command. It registers one pooled backend with
an ``AsyncContainer`` and borrows a backend from that pool for as long as one
directory call needs it: warmup, reuse and close are the container's job, and
a request never holds a connection longer than its own call.

The pool configuration lives here because an application -- not the framework,
and not a Service -- decides its backends (one database, one schema, one
credential, all from ``ConsoleSettings``).
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from rhosocial.agentplane.core.connection.async_ import (
    DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
    borrow,
)
from rhosocial.agentplane.core.container.async_ import AsyncContainer

from .org import UserDirectory
from .settings import ConsoleSettings

#: The container's name for the identity database's pool.
IDENTITY_BACKEND = "identity"


class ConsoleDatabase:
    """The composition root for the console's one database.

    ``opened()`` is the process boundary: it materialises the pool (which
    warms up its minimum) and closes it afterwards. ``directory()`` hands the
    page objects a directory that borrows one pooled backend per call, and
    ``borrow_backend()`` lends a single backend to a one-shot operation such as
    reading the system settings at startup.
    """

    def __init__(self, settings: ConsoleSettings) -> None:
        self._container = self._assemble(settings)

    @property
    def container(self) -> AsyncContainer:
        """The composition root that owns the pool (read-only use)."""
        return self._container

    def _assemble(self, settings: ConsoleSettings) -> AsyncContainer:
        """One container, one named backend, no database opened yet."""
        container = AsyncContainer(settings)
        container.register_backend(
            IDENTITY_BACKEND,
            lambda: self._pool(settings),
        )
        return container

    async def _pool(self, settings: ConsoleSettings) -> Any:
        """The pool the container owns: lazily imported, created once."""
        from rhosocial.activerecord.connection.pool.async_pool import AsyncBackendPool
        from rhosocial.activerecord.connection.pool.config import PoolConfig

        config = PoolConfig(
            min_size=1,
            max_size=max(1, settings.db_pool_size),
            timeout=DEFAULT_ACQUIRE_TIMEOUT_SECONDS,
            backend_factory=lambda: ConsoleDatabase.create_backend(settings),
        )
        return await AsyncBackendPool.create(config)

    @staticmethod
    def create_backend(settings: ConsoleSettings) -> Any:
        """One unconnected backend, configured from *settings*.

        The pool connects and introspects it; nothing here calls ``connect``.
        """
        from rhosocial.activerecord.backend.impl.postgres.backend import (
            AsyncPostgresBackend,
        )
        from rhosocial.activerecord.backend.impl.postgres.config import (
            PostgresConnectionConfig,
        )

        config = PostgresConnectionConfig(
            host=settings.db_host,
            port=settings.db_port,
            username=settings.db_user,
            password=settings.db_password,
            database=settings.db_name,
            sslmode=settings.db_sslmode,
            options=ConsoleDatabase.startup_options(settings),
        )
        return AsyncPostgresBackend(connection_config=config)

    @staticmethod
    def startup_options(settings: ConsoleSettings) -> dict[str, str]:
        """libpq options: UTC, and the identity database's schema first."""
        options = {"timezone": "UTC"}
        if settings.db_schema and settings.db_schema != "public":
            options["search_path"] = f"{settings.db_schema},public"
        return options

    @asynccontextmanager
    async def opened(self) -> AsyncIterator[ConsoleDatabase]:
        """Warm the pool up for this command, then close every connection."""
        await self._container.init()
        try:
            yield self
        finally:
            await self._container.close()

    async def directory(self) -> UserDirectory:
        """A directory that borrows one pooled backend per call."""
        return UserDirectory(pool=await self._container.backend(IDENTITY_BACKEND))

    @asynccontextmanager
    async def borrow_backend(self) -> AsyncIterator[Any]:
        """One borrowed backend, for a one-shot read or write."""
        pool = await self._container.backend(IDENTITY_BACKEND)
        async with borrow(pool) as handle:
            yield handle
