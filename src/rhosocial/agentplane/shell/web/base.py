# src/rhosocial/agentplane/shell/web/base.py

"""Shared web primitives: the Page envelope, templates and generic rendering.

Pure data and pure functions only: no Flask/FastAPI import, no await, no
threads. Adapters convert :class:`Page` into their framework's response.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class _Template(Protocol):
    def render(self, **context: Any) -> str: ...


class _Environment(Protocol):
    def get_template(self, name: str) -> _Template: ...


@dataclass(frozen=True)
class Page:
    """A fully rendered response: body plus wire facts, no framework types."""

    body: str
    status: int = 200
    headers: Mapping[str, str] = field(default_factory=dict)
    content_type: str = "text/html; charset=utf-8"


def environment(templates_dir: Path | None = None) -> _Environment:
    """Jinja environment over the framework templates (autoescaped HTML).

    Jinja2 is imported lazily so that importing the framework never requires
    the ``web`` extra.

    The i18n extension is installed with **null translations**: every template
    may call ``gettext`` and gets the English source string, so the framework's
    own pages are translatable without shipping catalogues. An application that
    installs real translations on its own environment overrides that, and the
    framework templates it renders are translated with it.
    """
    from jinja2 import Environment, FileSystemLoader, select_autoescape

    environment = Environment(
        loader=FileSystemLoader(str(templates_dir or TEMPLATES_DIR)),
        autoescape=select_autoescape(["html"]),
        extensions=["jinja2.ext.i18n"],
    )
    environment.install_null_translations(newstyle=True)
    return environment


def render_page(
    env: _Environment,
    template: str,
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
    **context: Any,
) -> Page:
    """Render one template into a Page."""
    return Page(
        body=env.get_template(template).render(**context),
        status=status,
        headers=dict(headers or {}),
    )


def json_page(
    payload: Mapping[str, Any],
    *,
    status: int = 200,
    headers: Mapping[str, str] | None = None,
) -> Page:
    """A Page whose body is one JSON document.

    Used where a page answers an in-place ``fetch`` instead of a navigation:
    same envelope, same adapter, only the media type changes. ``Vary: Accept``
    tells a cache the answer depended on negotiation.
    """
    body = json.dumps(dict(payload), default=str, ensure_ascii=False, sort_keys=True)
    merged = {"Vary": "Accept", **dict(headers or {})}
    return Page(
        body=body,
        status=status,
        headers=merged,
        content_type="application/json",
    )


def pretty(value: Any) -> str:
    """Stable, human-readable rendering of an action result."""
    try:
        return json.dumps(value, indent=2, default=str, ensure_ascii=False, sort_keys=True)
    except TypeError:
        return str(value)


def payload_page(title: str, payload: Any, *, status: int = 200) -> Page:
    """Generic HTML page for an action result when no template is declared."""
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{_escape(title)}</title></head><body>"
        f"<h1>{_escape(title)}</h1><pre>{_escape(pretty(payload))}</pre>"
        "</body></html>"
    )
    return Page(body=body, status=status)


def error_page(exc: Any, *, status: int) -> Page:
    """Generic HTML page for a semantic error."""
    code = getattr(exc, "code", "internal_error")
    message = str(exc)
    body = (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        f"<title>{_escape(code)}</title></head><body>"
        f"<h1>{_escape(code)}</h1><p>{_escape(message)}</p>"
        "</body></html>"
    )
    return Page(body=body, status=status)


def _escape(text: object) -> str:
    from markupsafe import escape

    return str(escape(str(text)))
