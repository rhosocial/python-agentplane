# tests/unit/test_csrf.py
from __future__ import annotations

import pytest

from rhosocial.agentplane import ActionContext, CsrfConfig, PermissionDenied
from rhosocial.agentplane.security.csrf.async_ import AsyncCsrfFeature
from rhosocial.agentplane.security.csrf.base import check, cookie_header, verify
from rhosocial.agentplane.security.csrf.sync import CsrfFeature


def test_verify_requires_both_and_equal() -> None:
    assert verify("abc", "abc") is True
    assert verify("abc", "abd") is False
    assert verify(None, "abc") is False
    assert verify("abc", None) is False


def test_read_methods_pass_without_token() -> None:
    assert check(CsrfConfig(), method="GET", cookie=None) is True


def test_write_methods_require_the_pair() -> None:
    config = CsrfConfig()
    assert check(config, method="POST", cookie="abc", form={"csrf_token": "abc"}) is True
    assert check(config, method="POST", cookie="abc", form={"csrf_token": "x"}) is False
    assert check(config, method="POST", cookie=None, form={"csrf_token": "abc"}) is False
    assert check(config, method="POST", cookie="abc", header="abc") is True


def test_cookie_header_is_not_httponly() -> None:
    header = cookie_header(CsrfConfig(secure=True), "token")
    assert "csrf_token=token" in header
    assert "HttpOnly" not in header
    assert "SameSite=Lax" in header
    assert "Secure" in header


def _ctx(
    method: str,
    *,
    cookie: str | None,
    header: str | None = None,
    form: dict[str, str] | None = None,
) -> ActionContext:
    ctx = ActionContext()
    ctx.transport["http"] = {
        "method": method,
        "csrf": {"cookie": cookie, "header": header, "form": form or {}},
    }
    return ctx


def test_sync_feature_allows_read_and_rejects_bad_write() -> None:
    feature = CsrfFeature()
    assert feature.wrap(lambda ctx: "ok", _ctx("GET", cookie=None)) == "ok"
    with pytest.raises(PermissionDenied):
        feature.wrap(lambda ctx: "ok", _ctx("POST", cookie="a", form={"csrf_token": "b"}))
    assert (
        feature.wrap(lambda ctx: "ok", _ctx("POST", cookie="a", form={"csrf_token": "a"})) == "ok"
    )


async def test_async_feature_matches_sync_semantics() -> None:
    feature = AsyncCsrfFeature()

    async def action(ctx):
        return "ok"

    assert await feature.wrap(action, _ctx("GET", cookie=None)) == "ok"
    with pytest.raises(PermissionDenied):
        await feature.wrap(action, _ctx("POST", cookie="a", form={"csrf_token": "b"}))
    assert await feature.wrap(action, _ctx("POST", cookie="a", header="a")) == "ok"
