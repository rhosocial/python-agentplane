# apps/console/tests/test_widgets.py
"""Dashboard cards: links cost no request, summaries fetch, a failure stays local."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.registry import AppCard  # noqa: E402
from rhosocial.agentplane_console.widgets import MAX_ITEMS, WidgetService  # noqa: E402

from rhosocial.agentplane.registry import WidgetDescriptor  # noqa: E402

SUMMARY_URL = "https://ghat.example/widgets/latest-runs"


def _widget(
    widget_id: str,
    kind: str,
    *,
    url: str = "",
    title: dict[str, str] | None = None,
    required: str | None = None,
) -> WidgetDescriptor:
    return WidgetDescriptor(
        id=widget_id,
        kind=kind,
        title=title if title is not None else {"en": widget_id, "zh_CN": f"{widget_id} (zh)"},
        url=url,
        required_permission=required,
    )


def _app(*widgets: WidgetDescriptor) -> AppCard:
    return AppCard(url="https://ghat.example", app_id="ghat", widgets=widgets)


def _service(handler: Callable[[httpx.Request], httpx.Response]) -> WidgetService:
    return WidgetService(client=httpx.AsyncClient(transport=httpx.MockTransport(handler)))


async def test_a_link_card_is_rendered_without_a_request() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a link card must not fetch: {request.url}")

    widget = _widget(
        "open",
        "link",
        url="https://ghat.example/",
        title={"en": "Open tracker", "zh_CN": "打开 tracker"},
    )

    (card,) = await _service(handler).cards((_app(widget),), locale="zh_CN")

    assert (card.app_id, card.widget_id, card.kind) == ("ghat", "open", "link")
    assert card.href == "https://ghat.example/"
    assert card.title == "打开 tracker"
    assert card.items == ()
    assert card.error == ""


async def test_a_summary_card_sends_the_credentials_and_parses_the_items() -> None:
    seen: list[httpx.Request] = []
    answer = {
        "title": "最近运行",
        "items": [
            {
                "label": "deploy",
                "detail": "success",
                "severity": "info",
                "at": "2026-12-17T09:18:45Z",
                "href": "https://ghat.example/runs/1",
            },
            {"label": "test", "detail": "1 failure", "severity": "error"},
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=answer)

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL, required="ghat.runs:read")

    cards = await _service(handler).cards(
        (_app(widget),),
        locale="zh_CN",
        token="service-token",
        scopes=frozenset({"ghat.runs:read"}),
    )

    (request,) = seen
    assert str(request.url) == SUMMARY_URL
    assert request.headers["accept"] == "application/json"
    assert request.headers["accept-language"] == "zh_CN, en;q=0.8"
    assert request.headers["authorization"] == "Bearer service-token"

    (card,) = cards
    assert (card.kind, card.title) == ("summary", "最近运行")
    assert [item.label for item in card.items] == ["deploy", "test"]
    assert card.items[0].at == "2026-12-17T09:18:45Z"
    assert card.items[0].href == "https://ghat.example/runs/1"
    assert card.items[1].severity == "error"
    assert card.error == ""


async def test_a_summary_without_the_required_permission_is_skipped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"a refused card must not fetch: {request.url}")

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL, required="ghat.runs:read")

    cards = await _service(handler).cards((_app(widget),), locale="en", scopes=frozenset())

    assert cards == ()


async def test_an_http_failure_is_a_card_with_the_widget_message() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="<html>boom</html>")

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL)

    (card,) = await _service(handler).cards((_app(widget),), locale="en")

    assert card.error
    assert "500" in card.error
    assert card.items == ()
    assert card.title == "latest-runs"


async def test_a_body_that_is_not_json_is_a_card_with_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html>not json</html>")

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL)

    (card,) = await _service(handler).cards((_app(widget),), locale="en")

    assert card.error
    assert card.items == ()


async def test_a_summary_without_an_items_list_is_a_card_with_an_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"title": "Nothing to show"})

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL)

    (card,) = await _service(handler).cards((_app(widget),), locale="en")

    assert "items list" in card.error
    assert card.items == ()


async def test_a_kind_this_console_cannot_render_is_skipped() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError(f"an unsupported kind must not fetch: {request.url}")

    reserved = _widget("live", "embed", url="https://ghat.example/embed")
    unknown = _widget("scorecard", "scorecard", url="https://ghat.example/scorecard")

    cards = await _service(handler).cards((_app(reserved, unknown),), locale="en")

    assert cards == ()


async def test_a_summary_is_capped_and_carries_no_authorization_without_a_token() -> None:
    seen: list[httpx.Request] = []
    answer = {"items": [{"label": f"run-{index}"} for index in range(MAX_ITEMS + 5)]}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=answer)

    widget = _widget("latest-runs", "summary", url=SUMMARY_URL)

    (card,) = await _service(handler).cards((_app(widget),), locale="en")

    assert len(card.items) == MAX_ITEMS
    assert card.items[0].label == "run-0"
    assert "authorization" not in seen[0].headers
