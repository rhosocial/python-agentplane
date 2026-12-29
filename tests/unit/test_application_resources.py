# tests/unit/test_application_resources.py
"""The request-scoped resources an Application hands to every Action.

Only the storage seam is framework-defined. A container of either track
contributes it; a stub that carries no storage contributes nothing.
"""

from __future__ import annotations

from rhosocial.agentplane.application.base import default_resources
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.core.container.sync import Container


def test_a_sync_container_contributes_its_storage() -> None:
    container = Container()

    assert default_resources(container) == {"db": container.storage}


def test_an_async_container_contributes_its_storage() -> None:
    container = AsyncContainer()

    assert default_resources(container) == {"db": container.storage}


def test_a_stub_without_storage_contributes_nothing() -> None:
    assert default_resources(object()) == {}
