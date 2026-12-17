# tests/unit/test_locale.py
"""The language policy: negotiation, catalogues, direction and modes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from rhosocial.agentplane.core.locale import FIXED, LocalePolicy

SIX = ("en", "zh-CN", "ar", "fr", "ru", "es")


def _policy(**overrides) -> LocalePolicy:
    values = {"locale_mode": "auto", "locale_default": "en"}
    values.update(overrides)
    return LocalePolicy.from_values(values, available=SIX)


@pytest.mark.parametrize(
    ("cookie", "header", "expected"),
    [
        (None, "zh-TW", "zh-CN"),
        (None, "zh-Hans-CN", "zh-CN"),
        (None, "pt-BR, en;q=0.5", "es"),
        (None, "uk-UA", "ru"),
        (None, "fa", "ar"),
        ("fr", "en", "fr"),
        (None, "de-DE", "en"),
        (None, "fr;q=0, en;q=0.9", "en"),
        (None, "*", "en"),
        (None, "not a language", "en"),
        (None, None, "en"),
        ("xx", "ru;q=0.8, es;q=0.9", "es"),
    ],
)
def test_negotiation(cookie: str | None, header: str | None, expected: str) -> None:
    assert _policy().resolve(cookie=cookie, accept_language=header) == expected


def test_quality_orders_the_tags() -> None:
    assert LocalePolicy.order("fr;q=0.3, ru, es;q=0.6, ar;q=0") == ("ru", "es", "fr")


def test_a_fixed_policy_ignores_every_choice() -> None:
    policy = _policy(locale_mode="fixed", locale="zh-CN")

    assert policy.mode == FIXED
    assert policy.resolve(cookie="fr", accept_language="ru") == "zh-CN"
    assert policy.switcher() is False


def test_auto_mode_offers_the_switcher() -> None:
    assert _policy().switcher() is True


def test_one_language_offers_no_switcher() -> None:
    policy = LocalePolicy.from_values({"locale_default": "en"}, available=("en",))

    assert policy.switcher() is False


def test_the_tag_has_three_views() -> None:
    policy = _policy()

    assert policy.catalog("zh-CN") == "zh_CN"
    assert policy.catalog("zh-TW") == "zh_CN"
    assert policy.direction("ar") == "rtl"
    assert policy.direction("ar-EG") == "rtl"
    assert policy.direction("en") == "ltr"
    assert policy.html("ar") == {"lang": "ar", "dir": "rtl"}


def test_names_come_from_the_builtins_then_the_catalogue() -> None:
    policy = _policy()

    assert policy.name("zh-CN") == "简体中文"
    assert policy.name("de") == "de"


def test_the_switcher_lists_the_un_languages_first() -> None:
    policy = LocalePolicy.from_values(
        {}, available=("de", "fr", "en", "zh-CN"), labels={"de": "Deutsch"}
    )

    assert policy.languages() == (
        ("en", "English"),
        ("zh-CN", "简体中文"),
        ("fr", "Français"),
        ("de", "Deutsch"),
    )


def test_a_catalogue_directory_is_discovered_with_its_metadata(tmp_path: Path) -> None:
    for code, meta in (
        ("en", None),
        ("fr", {"name": "Français"}),
        ("he", {"name": "עברית", "direction": "rtl"}),
    ):
        messages = tmp_path / code / "LC_MESSAGES"
        messages.mkdir(parents=True)
        (messages / "messages.po").write_text("", encoding="utf-8")
        if meta is not None:
            (tmp_path / code / "locale.json").write_text(json.dumps(meta), encoding="utf-8")

    policy = LocalePolicy.discover([tmp_path])

    assert policy.available == frozenset({"en", "fr", "he"})
    assert policy.name("he") == "עברית"
    assert policy.direction("he") == "rtl"
    assert policy.direction("fr") == "ltr"


def test_an_extra_directory_overrides_a_builtin_name(tmp_path: Path) -> None:
    extra = tmp_path / "fr" / "LC_MESSAGES"
    extra.mkdir(parents=True)
    (extra / "messages.po").write_text("", encoding="utf-8")
    (tmp_path / "fr" / "locale.json").write_text('{"name": "Français (site)"}', encoding="utf-8")

    policy = LocalePolicy.discover([tmp_path])

    assert policy.name("fr") == "Français (site)"
