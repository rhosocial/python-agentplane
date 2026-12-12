# tests/unit/test_container_storage.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import (
    SchemaState,
    StorageUnavailable,
    TablePrefix,
    ValidationError,
)
from rhosocial.agentplane.core.connection.async_ import borrow as aborrow
from rhosocial.agentplane.core.connection.sync import borrow
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container
from rhosocial.agentplane.core.lifecycle.async_ import AsyncStorageLifecycle
from rhosocial.agentplane.core.lifecycle.sync import StorageLifecycle
from rhosocial.agentplane.core.storage.async_ import AsyncNullStorage, AsyncStorageModule
from rhosocial.agentplane.core.storage.sync import NullStorage, StorageModule


class _Backend:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _AsyncBackend:
    def __init__(self) -> None:
        self.closed = False

    async def aclose(self) -> None:
        self.closed = True


class _Storage(StorageModule):
    def __init__(self) -> None:
        self.prefix = TablePrefix("demo_")
        self.scopes = 0

    def connection(self, timeout: float = 2.0):
        from contextlib import contextmanager

        @contextmanager
        def scope():
            self.scopes += 1
            yield "handle"

        return scope()

    def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    def schema_state(self) -> SchemaState:
        return SchemaState(missing_tables=("demo_items",))


class _AsyncStorage(AsyncStorageModule):
    def __init__(self) -> None:
        self.prefix = TablePrefix("demo_")

    def connection(self, timeout: float = 2.0):
        from contextlib import asynccontextmanager

        @asynccontextmanager
        async def scope():
            yield "handle"

        return scope()

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    def schema_state(self) -> SchemaState:
        return SchemaState()


class _Lifecycle(StorageLifecycle):
    def __init__(self) -> None:
        self.calls: list[str] = []

    def initialize_storage(self) -> None:
        self.calls.append("init")

    def upgrade_storage(self) -> None:
        self.calls.append("upgrade")


class _AsyncLifecycle(AsyncStorageLifecycle):
    def __init__(self) -> None:
        self.calls: list[str] = []

    async def initialize_storage(self) -> None:
        self.calls.append("init")

    async def upgrade_storage(self) -> None:
        self.calls.append("upgrade")


def test_table_prefix_validation() -> None:
    assert TablePrefix("sm_") == "sm_"
    assert TablePrefix("") == ""
    with pytest.raises(ValidationError):
        TablePrefix("Sm_")
    with pytest.raises(ValidationError):
        TablePrefix("x" * 64)


def test_schema_state_never_decides_readiness() -> None:
    state = SchemaState(missing_tables=("a",))
    assert state.decides_readiness is False
    assert state.as_dict()["missing_tables"] == ["a"]


def test_container_defaults_to_null_storage() -> None:
    container = Container()
    assert isinstance(container.storage, NullStorage)
    assert container.real_storage() is None
    assert container.schema_state().not_applicable is True


def test_container_named_backends_and_services() -> None:
    container = Container()
    backend = _Backend()
    container.register_backend("default", lambda: backend)
    container.register_service("svc", object())

    assert container.backend("default") is backend
    assert container.backend("default") is backend
    with pytest.raises(KeyError):
        container.backend("missing")
    with pytest.raises(ValidationError):
        container.register_backend("default", lambda: backend)

    container.init()
    container.close()
    assert backend.closed is True
    container.close()


def test_container_lifecycle_registration() -> None:
    container = Container()
    assert container.lifecycle is None
    lifecycle = _Lifecycle()
    container.register_lifecycle(lifecycle)
    assert container.lifecycle is lifecycle


def test_borrow_maps_acquire_timeout_to_unavailable() -> None:
    class _Timeout(StorageModule):
        prefix = TablePrefix("t_")

        def connection(self, timeout: float = 2.0):
            raise TimeoutError("pool exhausted")

        def ping(self, timeout_seconds: float = 2.0) -> bool:
            return True

        def schema_state(self) -> SchemaState:
            return SchemaState()

    with pytest.raises(StorageUnavailable):
        with borrow(_Timeout()):
            pass


def test_borrow_yields_handle() -> None:
    storage = _Storage()
    with borrow(storage) as handle:
        assert handle == "handle"
    assert storage.scopes == 1


async def test_async_container_close_is_awaited() -> None:
    container = AsyncContainer()
    backend = _AsyncBackend()
    container.register_backend("default", lambda: backend)
    await container.init()
    await container.close()
    assert backend.closed is True


async def test_async_borrow_maps_timeout() -> None:
    class _Timeout(AsyncStorageModule):
        prefix = TablePrefix("t_")

        def connection(self, timeout: float = 2.0):
            raise TimeoutError("pool exhausted")

        async def ping(self, timeout_seconds: float = 2.0) -> bool:
            return True

        def schema_state(self) -> SchemaState:
            return SchemaState()

    with pytest.raises(StorageUnavailable):
        async with aborrow(_Timeout()):
            pass


async def test_async_storage_seam() -> None:
    storage = _AsyncStorage()
    async with storage.connection() as handle:
        assert handle == "handle"
    assert await storage.ping() is True
    assert isinstance(AsyncNullStorage().schema_state(), SchemaState)
