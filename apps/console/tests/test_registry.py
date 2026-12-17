# apps/console/tests/test_registry.py
"""Pulling manifests: a good application, an absent one, and a bad document."""

from __future__ import annotations

import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.registry import AppRegistry  # noqa: E402

DOCUMENT = {
    "schema_version": 1,
    "app_id": "ghat",
    "name": "GitHub Actions Tracker",
    "version": "1.0.0-dev1",
    "source": "https://github.com/rhosocial/python-github-actions-tracker",
    "license": "Apache-2.0",
    "languages": ["en", "zh-CN"],
    "default_language": "en",
    "entry_points": {"web": "https://good.example/"},
    "health": {"live": "https://good.example/livez"},
    "identity": {"binding": "token_claims"},
    "permissions": [{"name": "ghat.runs:read", "label": {"en": "Read runs"}}],
    "widgets": [
        {
            "id": "open",
            "kind": "link",
            "title": {"en": "Open tracker"},
            "url": "https://good.example/",
        },
        {
            "id": "live",
            "kind": "embed",
            "title": {"en": "Embedded view"},
            "url": "https://good.example/embed",
        },
        {
            "id": "scorecard",
            "kind": "scorecard",
            "title": {"en": "A newer console"},
            "url": "https://good.example/scorecard",
        },
        {
            "id": "latest-runs",
            "kind": "summary",
            "title": {"en": "Latest runs"},
            "url": "https://good.example/widgets/latest-runs",
            "required_permission": "ghat.runs:read",
        },
    ],
    "feeds": [],
    "capabilities": {},
}


def _transport(counter: list[str] | None = None) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if counter is not None:
            counter.append(str(request.url))
        if request.url.host == "good.example":
            return httpx.Response(200, json=DOCUMENT)
        if request.url.host == "missing.example":
            return httpx.Response(404)
        return httpx.Response(200, json={"app_id": "not valid"})

    return httpx.MockTransport(handler)


async def test_a_good_manifest_becomes_a_card() -> None:
    registry = AppRegistry(
        ("https://good.example",), client=httpx.AsyncClient(transport=_transport())
    )

    (card,) = await registry.cards()

    assert card.reachable
    assert (card.app_id, card.name, card.version) == (
        "ghat",
        "GitHub Actions Tracker",
        "1.0.0-dev1",
    )
    assert card.permissions == 1
    assert card.languages == ("en", "zh-CN")


async def test_the_card_carries_the_web_entry_point_and_the_renderable_widgets() -> None:
    registry = AppRegistry(
        ("https://good.example",), client=httpx.AsyncClient(transport=_transport())
    )

    (card,) = await registry.cards()

    assert card.web == "https://good.example/"
    # The dashboard's order is the manifest's order; ``embed`` is reserved and an
    # unknown kind belongs to a newer console, so neither reaches a page here.
    assert [widget.id for widget in card.widgets] == ["open", "latest-runs"]
    assert [widget.kind for widget in card.widgets] == ["link", "summary"]


async def test_a_missing_application_is_a_card_with_an_error() -> None:
    registry = AppRegistry(
        ("https://missing.example",), client=httpx.AsyncClient(transport=_transport())
    )

    (card,) = await registry.cards()

    assert not card.reachable
    assert card.error


async def test_an_invalid_document_is_reported_not_raised() -> None:
    registry = AppRegistry(
        ("https://broken.example",), client=httpx.AsyncClient(transport=_transport())
    )

    (card,) = await registry.cards()

    assert not card.reachable
    assert "app id" in card.error


async def test_cards_are_reused_until_the_ttl_and_refresh_forces_a_pull() -> None:
    calls: list[str] = []
    registry = AppRegistry(
        ("https://good.example",),
        ttl_seconds=60,
        client=httpx.AsyncClient(transport=_transport(calls)),
    )

    first = await registry.cards()
    second = await registry.cards()
    assert len(calls) == 1
    assert first == second

    refreshed = await registry.cards(refresh=True)
    assert len(calls) == 2
    assert refreshed == first
