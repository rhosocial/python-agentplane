# src/rhosocial/agentplane/shell/rest/render.py

"""Shared, protocol-light rendering helpers."""

from __future__ import annotations

from typing import Any

from ...views import render_view


def to_payload(view: Any) -> dict[str, Any] | list[Any]:
    """Turn V into a JSON-compatible top-level payload.

    ``Bounded``/``Result`` expose ``as_dict``; dataclasses are converted;
    scalars are wrapped so both Flask and FastAPI can serialize them uniformly.
    """
    payload = render_view(view)
    if isinstance(payload, (dict, list)):
        return payload
    return {"data": payload}
