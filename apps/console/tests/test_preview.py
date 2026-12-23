# apps/console/tests/test_preview.py
"""Every page renders from fixtures, for every language, without a service."""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.preview import PreviewPages  # noqa: E402

from rhosocial.agentplane.security.base import Principal  # noqa: E402

PAGES = (
    "dashboard",
    "apps",
    "assistant",
    "users",
    "roles",
    "groups",
    "group",
    "permissions",
    "audit",
    "accounts",
    "forbidden",
    "missing",
)


async def test_every_page_renders_in_every_language(tmp_path: Path) -> None:
    written = await PreviewPages().render(tmp_path, locales=("en", "zh-CN", "ar"))

    assert len(written) == len(PAGES) * 3
    for page in PAGES:
        for locale in ("en", "zh-CN", "ar"):
            assert (tmp_path / f"{page}.{locale}.html").is_file()
            assert (tmp_path / f"{page}.{locale}.html").stat().st_size > 0


async def test_the_arabic_pages_are_right_to_left(tmp_path: Path) -> None:
    await PreviewPages().render(tmp_path, locales=("ar",))

    for page in PAGES:
        text = (tmp_path / f"{page}.ar.html").read_text(encoding="utf-8")
        assert 'dir="rtl"' in text


async def test_no_page_carries_inline_script_or_handler(tmp_path: Path) -> None:
    await PreviewPages().render(tmp_path, locales=("en",))

    for page in PAGES:
        text = (tmp_path / f"{page}.en.html").read_text(encoding="utf-8")
        assert not re.search(r"<script(?![^>]*\bsrc=)", text, re.IGNORECASE)
        assert not re.search(r"\son[a-z]+\s*=", text, re.IGNORECASE)


async def test_a_read_only_principal_sees_no_write_form(tmp_path: Path) -> None:
    preview = PreviewPages()
    reader = Principal(
        "reader",
        frozenset({"console.users:read", "console.roles:read", "console.groups:read"}),
        claims={},
    )

    users = await preview.pages.users(reader, locale="en", url="/users")
    group = await preview.pages.group_detail(1, principal=reader, locale="en", url="/groups/1")

    assert "/users/1/roles" not in users.body
    assert "Add member" not in group.body
    # The navigation still offers what the reader may open.
    assert 'href="/users"' in users.body
    assert 'href="/audit"' not in users.body


async def test_a_principal_without_a_permission_is_refused() -> None:
    preview = PreviewPages()
    nobody = Principal("nobody", frozenset(), claims={})

    page = await preview.pages.groups(nobody, locale="en", url="/groups")

    assert page.status == 403
