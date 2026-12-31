# apps/console/tests/test_schema_provisioning.py
"""The console's deployment step: create ``system_settings`` once, on PostgreSQL.

The database and the per-test schema come from ``conftest.py``; this file only
asks the provisioning step what it answers when the table is absent and when it
is present.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import pytest_asyncio

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.models import (  # noqa: E402
    SchemaModules,
    SchemaProvisioner,
)

from .support.postgres import DDL  # noqa: E402


@pytest_asyncio.fixture(loop_scope="session")
async def empty_table(database: Any):
    """The session database with the console table dropped."""
    definitions = SchemaModules.for_dialect(database.dialect)
    sql, params = definitions.system_settings_drop(database.dialect).to_sql()
    await database.execute(sql, params, options=DDL)
    database.introspector.clear_cache()
    return database


class TestSchemaModules:
    def test_the_console_has_a_postgres_module(self) -> None:
        assert SchemaModules.BY_DIALECT["postgres"].endswith("models.impl.postgres")

    def test_a_dialect_without_a_module_is_refused(self) -> None:
        class Unknown:
            name = "oracle"

        with pytest.raises(ValueError, match="no console schema module"):
            SchemaModules.for_dialect(Unknown())


class TestSchemaProvisioner:
    async def test_the_first_run_creates_the_table(self, empty_table: Any) -> None:
        assert await SchemaProvisioner(empty_table).provision() is True
        assert await empty_table.introspector.table_exists("system_settings")

    async def test_the_second_run_writes_nothing(self, empty_table: Any) -> None:
        assert await SchemaProvisioner(empty_table).provision() is True
        assert await SchemaProvisioner(empty_table).provision() is False
        assert await empty_table.introspector.table_exists("system_settings")

    async def test_the_table_name_comes_from_the_backends_module(self, empty_table: Any) -> None:
        assert SchemaProvisioner(empty_table).table_name == "system_settings"
