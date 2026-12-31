# apps/console/tests/test_database.py
"""The console's database: one pooled backend, borrowed per call.

The served console never opens a bare backend per command. ``ConsoleDatabase``
registers a pool with the framework's container; a directory call borrows one
backend from it and resolves the library's models through that connection's
context, so two calls cannot fight over class-level binding.

No PostgreSQL is required here: the pool is exercised over SQLite, which uses
the same ``AsyncBackendPool``, and the PostgreSQL assembly is checked by
construction, never by connecting.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.activerecord.backend.impl.sqlite.backend import (  # noqa: E402
    AsyncSQLiteBackend,
)
from rhosocial.activerecord.connection.pool.async_pool import AsyncBackendPool  # noqa: E402
from rhosocial.activerecord.connection.pool.config import PoolConfig  # noqa: E402
from rhosocial.agentplane_console.database import (  # noqa: E402
    IDENTITY_BACKEND,
    ConsoleDatabase,
)
from rhosocial.agentplane_console.org import UserDirectory  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402
from rhosocial.user.models.identity.models import AsyncUser  # noqa: E402
from rhosocial.user.models.impl.postgres.schema import (
    create_all_async,
    drop_all_async,
)  # noqa: E402

from rhosocial.agentplane import ValidationError  # noqa: E402


@pytest_asyncio.fixture
async def pooled(tmp_path: Path) -> Any:
    """A pool over a seeded SQLite identity database, models left unbound."""
    path = str(tmp_path / "identity.db")
    seed = AsyncSQLiteBackend(database=path)
    await seed.connect()
    for model in UserDirectory.MODELS:
        model.__backend__ = seed
    await create_all_async(seed)
    await AsyncUser().save()

    pool = await AsyncBackendPool.create(
        PoolConfig(
            min_size=1,
            max_size=2,
            backend_factory=lambda: AsyncSQLiteBackend(database=path),
        )
    )
    # The proof that borrowing is what binds: no model carries a backend.
    for model in UserDirectory.MODELS:
        model.__backend__ = None
    try:
        yield pool
    finally:
        await pool.close()
        for model in UserDirectory.MODELS:
            model.__backend__ = seed
        await drop_all_async(seed)
        for model in UserDirectory.MODELS:
            model.__backend__ = None
        await seed.disconnect()


def test_a_directory_needs_exactly_one_source() -> None:
    with pytest.raises(TypeError):
        UserDirectory()

    with pytest.raises(TypeError):
        UserDirectory(object(), pool=object())  # type: ignore[arg-type]


async def test_a_pooled_directory_resolves_models_through_each_borrow(pooled: Any) -> None:
    directory = UserDirectory(pool=pooled)

    rows = await directory.users()

    assert len(rows) == 1
    # Borrowing must not leave a class-level binding behind.
    assert all(model.__backend__ is None for model in UserDirectory.MODELS)


def test_the_container_registers_the_identity_pool() -> None:
    database = ConsoleDatabase(ConsoleSettings())

    with pytest.raises(ValidationError):
        database.container.register_backend(IDENTITY_BACKEND, lambda: None)


def test_the_postgres_backend_is_configured_but_never_connected() -> None:
    from rhosocial.activerecord.backend.impl.postgres.backend import AsyncPostgresBackend

    settings = ConsoleSettings(
        db_host="db.example",
        db_schema="identity",
        db_pool_size=3,
    )

    backend = ConsoleDatabase.create_backend(settings)

    assert isinstance(backend, AsyncPostgresBackend)
    assert backend.config.host == "db.example"
    assert ConsoleDatabase.startup_options(settings) == {
        "timezone": "UTC",
        "search_path": "identity,public",
    }
