# apps/console/src/rhosocial/agentplane_console/widgets.py

"""The dashboard cards, fetched from the applications and rendered as data.

A manifest declares *what* an application offers; this module turns that
declaration into what a page shows. A ``link`` card is navigation and costs no
request; a ``summary`` card is fetched as JSON and shown as a list of items. One
application being slow, offline or wrong about its own payload is a card with an
error, never an exception that blanks the whole dashboard -- the same discipline
the manifest registry follows.

Applications answer with data, never HTML: every field ends up escaped by the
template, so a careless or compromised application cannot inject markup into the
console. ``docs/domain-app-spec.md`` (section 4.3) is the contract this follows.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from .registry import AppCard

#: The most items one summary card shows, however many the application sends.
MAX_ITEMS = 20
#: The severities a summary item may carry; anything else is shown as ``info``.
SEVERITIES = frozenset({"info", "warn", "error"})
#: How much of an error message a card keeps, so a stack of HTML stays out of it.
MAX_ERROR = 240


@dataclass(frozen=True)
class SummaryItem:
    """One line of a summary card, as the application localised it."""

    label: str = ""
    detail: str = ""
    severity: str = "info"
    at: str = ""
    href: str = ""


@dataclass(frozen=True)
class WidgetCard:
    """One card the dashboard renders; ``error`` replaces ``items`` on failure."""

    app_id: str
    widget_id: str
    title: str
    kind: str
    href: str = ""
    items: tuple[SummaryItem, ...] = ()
    error: str = ""


class WidgetService:
    """Turn manifest widgets into cards, with one fetch per summary widget.

    The service keeps no state beyond the client and the timeout, so one value
    serves every page. The client is injected in tests (an
    ``httpx.MockTransport``); production creates one per call, so an application
    that hangs cannot hold a connection past the timeout.
    """

    def __init__(
        self, *, client: httpx.AsyncClient | None = None, timeout_seconds: float = 4.0
    ) -> None:
        self._client = client
        self._timeout = timeout_seconds

    async def cards(
        self,
        apps: tuple[AppCard, ...],
        *,
        locale: str,
        token: str = "",
        scopes: frozenset[str] = frozenset(),
    ) -> tuple[WidgetCard, ...]:
        """Every card the applications offer, in declaration order.

        A card whose ``required_permission`` the caller lacks is left out, and so
        is a kind this console cannot render; nothing here raises.
        """
        cards: list[WidgetCard] = []
        for app in apps:
            for widget in app.widgets:
                card = await self._card(app, widget, locale=locale, token=token, scopes=scopes)
                if card is not None:
                    cards.append(card)
        return tuple(cards)

    async def _card(
        self, app: AppCard, widget: Any, *, locale: str, token: str, scopes: frozenset[str]
    ) -> WidgetCard | None:
        """One card, or ``None`` for a kind this console does not render."""
        if widget.kind == "link":
            return WidgetCard(
                app_id=app.app_id,
                widget_id=widget.id,
                title=self._localised(widget.title, locale, widget.id),
                kind="link",
                href=widget.url,
            )
        if widget.kind != "summary":
            return None
        required = widget.required_permission
        if required and required not in scopes:
            return None
        return await self._summary(app, widget, locale=locale, token=token)

    async def _summary(self, app: AppCard, widget: Any, *, locale: str, token: str) -> WidgetCard:
        """Fetch one summary widget, reporting any failure as the card's error."""
        headers = {
            "Accept": "application/json",
            "Accept-Language": f"{locale}, en;q=0.8",
        }
        if token:
            headers["Authorization"] = f"Bearer {token}"
        owned = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await client.get(widget.url, headers=headers)
            response.raise_for_status()
            payload = response.json()
            items = self._items(payload)
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            return WidgetCard(
                app_id=app.app_id,
                widget_id=widget.id,
                title=self._localised(widget.title, locale, widget.id),
                kind="summary",
                error=str(exc)[:MAX_ERROR],
            )
        finally:
            if owned:
                await client.aclose()
        declared = self._localised(widget.title, locale, widget.id)
        return WidgetCard(
            app_id=app.app_id,
            widget_id=widget.id,
            title=self._localised(payload.get("title"), locale, declared),
            kind="summary",
            items=items,
        )

    @staticmethod
    def _items(payload: Any) -> tuple[SummaryItem, ...]:
        """The first :data:`MAX_ITEMS` items of a summary, each an object."""
        if not isinstance(payload, Mapping):
            raise ValueError("a summary must answer with an object")
        raw = payload.get("items")
        if not isinstance(raw, list):
            raise ValueError("a summary must answer with an items list")
        items: list[SummaryItem] = []
        for entry in raw[:MAX_ITEMS]:
            if not isinstance(entry, Mapping):
                raise ValueError("a summary item must be an object")
            severity = str(entry.get("severity") or "info").strip().lower()
            items.append(
                SummaryItem(
                    label=str(entry.get("label") or ""),
                    detail=str(entry.get("detail") or ""),
                    severity=severity if severity in SEVERITIES else "info",
                    at=str(entry.get("at") or ""),
                    href=str(entry.get("href") or ""),
                )
            )
        return tuple(items)

    @staticmethod
    def _localised(text: Any, locale: str, fallback: str = "") -> str:
        """What ``text`` says for ``locale``: the tag, ``en``, then the first value.

        A summary answers with one string, a manifest with a map of languages;
        both spellings of a tag (``zh_CN`` / ``zh-CN``) are accepted, because the
        console and the manifest disagree on the separator by convention.
        """
        if not isinstance(text, Mapping):
            return str(text or "") or fallback
        spellings = (locale, locale.replace("_", "-"), locale.replace("-", "_"), "en")
        for spelling in spellings:
            value = text.get(spelling)
            if value:
                return str(value)
        for value in text.values():
            if value:
                return str(value)
        return fallback
