# apps/console/src/rhosocial/agentplane_console/registry.py

"""The applications a console knows about, and the cards the dashboard shows.

An application publishes a manifest at ``/.well-known/agent-app.json``; the
registry pulls it, validates it through the framework's ``AppManifest``, and
keeps the last answer for a short time. A pull that fails is a card with an
error, never an exception that takes the dashboard down: one application being
offline is not a reason to show the operator nothing.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any

import httpx

from rhosocial.agentplane.registry import AppManifest, ManifestError


@dataclass(frozen=True)
class AppCard:
    """One application, as the catalogue and the dashboard show it.

    ``widgets`` carries the declarations the dashboard can render (unsupported
    kinds are already dropped by ``AppManifest.supported_widgets``); ``web`` is
    where a card sends the operator who wants the application itself.
    """

    url: str
    app_id: str = ""
    name: str = ""
    version: str = ""
    languages: tuple[str, ...] = ()
    permissions: int = 0
    widgets: tuple[Any, ...] = ()
    web: str = ""
    source: str = ""
    license: str = ""
    error: str = ""

    @property
    def reachable(self) -> bool:
        """Whether the last pull answered and validated."""
        return not self.error


class AppRegistry:
    """Pull manifests from configured applications, with a short cache.

    The registry is a value the application assembles once; ``cards`` is the
    only call a page makes, and it refreshes at most once per TTL. The client is
    injected in tests (an ``httpx.MockTransport``); production creates one per
    refresh, so a hung application cannot hold a connection open forever.
    """

    PATH = "/.well-known/agent-app.json"

    def __init__(
        self,
        urls: tuple[str, ...] = (),
        *,
        ttl_seconds: int = 60,
        client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 5.0,
    ) -> None:
        self._urls = tuple(url.rstrip("/") for url in urls if url)
        self._ttl = max(0, int(ttl_seconds))
        self._client = client
        self._timeout = timeout_seconds
        self._cards: tuple[AppCard, ...] = ()
        self._expires_at = 0.0

    @property
    def urls(self) -> tuple[str, ...]:
        """The applications this console was configured with."""
        return self._urls

    async def cards(self, *, refresh: bool = False) -> tuple[AppCard, ...]:
        """One card per configured application, refreshing the cache if stale."""
        now = time.monotonic()
        if not refresh and self._cards and now < self._expires_at:
            return self._cards
        self._cards = tuple([await self.fetch(url) for url in self._urls])
        self._expires_at = now + self._ttl
        return self._cards

    async def fetch(self, base_url: str) -> AppCard:
        """Pull and validate one application, reporting a failure as a card."""
        owned = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self._timeout)
        try:
            response = await client.get(
                f"{base_url}{self.PATH}", headers={"Accept": "application/json"}
            )
            response.raise_for_status()
            manifest = AppManifest.from_mapping(response.json())
        except (httpx.HTTPError, ManifestError, ValueError, TypeError) as exc:
            return AppCard(url=base_url, error=str(exc)[:240])
        finally:
            if owned:
                await client.aclose()
        return self.card(base_url, manifest)

    @staticmethod
    def card(base_url: str, manifest: AppManifest) -> AppCard:
        """The summary a list needs; the document stays in the application."""
        return AppCard(
            url=base_url,
            app_id=manifest.app_id,
            name=manifest.name,
            version=str(manifest.version),
            languages=manifest.languages,
            permissions=len(manifest.permissions),
            widgets=manifest.supported_widgets,
            web=manifest.entry_points.get("web", ""),
            source=manifest.source,
            license=manifest.license,
        )
