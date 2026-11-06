# tests/test_storage_modules.py
"""Storage seam: prefix discipline and the no-database answer."""

from __future__ import annotations

import asyncio

import pytest

from rhosocial.agentplane.core.errors import ValidationError
from rhosocial.agentplane.modules.storage import (
    NullStorage,
    SchemaState,
    StorageModule,
    TablePrefix,
)


def test_prefix_accepts_family_shapes() -> None:
    assert TablePrefix("sm_") == "sm_"
    assert TablePrefix("") == ""
    assert TablePrefix("u2_users_") == "u2_users_"


@pytest.mark.parametrize("bad", ["SM_", "3abc", "has-dash", "has space", "x" * 64])
def test_prefix_rejects_out_of_contract(bad: str) -> None:
    with pytest.raises(ValidationError):
        TablePrefix(bad)


def test_prefix_limit_leaves_room_for_names() -> None:
    # The 63-byte ceiling is about identifiers built as prefix + name.
    assert len(TablePrefix("x" * 63).encode()) == 63


def test_null_storage_is_honest() -> None:
    storage = NullStorage()
    assert storage.schema_state().decides_readiness is False
    state = storage.schema_state()
    assert state.not_applicable is True

    async def _scope() -> bool:
        async with storage.connection() as handle:
            return handle is None
        return False

    assert asyncio.run(_scope()) is True
    assert isinstance(storage, StorageModule)
    assert asyncio.run(storage.ping()) is True


def test_schema_state_wire_shape() -> None:
    state = SchemaState(missing_tables=("u2_users",))
    wire = state.as_dict()
    assert wire == {
        "missing_tables": ["u2_users"],
        "not_applicable": False,
        "decides_readiness": False,
    }
