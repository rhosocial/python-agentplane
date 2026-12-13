# tests/unit/test_views.py
from __future__ import annotations

from dataclasses import dataclass

import pytest

from rhosocial.agentplane import Bounded, Result, View, bounded, render_view


def test_bounded_as_dict() -> None:
    value = bounded([1, 2], has_more=True, hint="next page")
    payload = value.as_dict()
    assert payload["data"] == [1, 2]
    assert payload["has_more"] is True
    assert payload["hint"] == "next page"


def test_result_as_dict() -> None:
    value = Result(data={"id": 1}, meta={"total": 1})
    payload = value.as_dict()
    assert payload["data"] == {"id": 1}
    assert payload["meta"] == {"total": 1}


def test_bounded_is_a_view() -> None:
    assert isinstance(Bounded(data=[]), View)


@dataclass(frozen=True)
class _Plain:
    id: int


def test_render_view_handles_plain_values() -> None:
    assert render_view({"x": 1}) == {"x": 1}
    assert render_view(_Plain(id=1)) == {"id": 1}
    assert render_view(bounded([1]))["data"] == [1]


def test_render_view_dumps_pydantic_models() -> None:
    pydantic = pytest.importorskip("pydantic")

    class Item(pydantic.BaseModel):
        id: int
        at: str

    assert render_view(Item(id=1, at="now")) == {"id": 1, "at": "now"}
