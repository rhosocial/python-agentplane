# apps/console/tests/test_catalogs.py
"""The translation catalogues: complete, and nothing bypasses them.

A missing translation is invisible in review -- gettext falls back to the
English source -- so completeness is asserted against the msgids the templates
actually ask for. The pseudo-language then proves the reverse direction: with
every extracted string marked, any bare occurrence of an msgid in the rendered
page is text a template wrote itself instead of translating.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.i18n import (  # noqa: E402
    LOCALES_DIR,
    ConsoleLocales,
    Translations,
)
from rhosocial.agentplane_console.preview import PreviewPages  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402

#: Every msgid the templates and page objects ask for, in either quote style.
GETTEXT = re.compile(r"gettext\(\s*[\"']([^\"']+)[\"']\s*\)")

#: Short strings a page may legitimately print without translating (punctuation).
TRIVIAL = frozenset({"-", "?", "\u2014", "OK", "REST", "MCP", "CLI", "JSON", "ID"})


def _templates() -> Path:
    return Path(__file__).resolve().parents[1] / "src" / "rhosocial" / "agentplane_console"


def _msgids() -> set[str]:
    """Every string a template or page asks gettext for."""
    found: set[str] = set()
    base = _templates()
    for path in [*base.glob("templates/*.html"), base / "pages.py", base / "fastapi.py"]:
        found |= set(GETTEXT.findall(path.read_text(encoding="utf-8")))
    return found


def _catalogue(locale: str) -> set[str]:
    text = (LOCALES_DIR / locale / "LC_MESSAGES" / "messages.po").read_text(encoding="utf-8")
    return set(re.findall(r'^msgid "([^"]*)"', text, re.M))


def test_the_six_languages_have_a_catalogue() -> None:
    policy = ConsoleLocales.policy(None)

    assert policy.available == frozenset({"en", "zh-CN", "ar", "fr", "ru", "es"})


def test_a_deployment_can_add_a_catalogue_directory(tmp_path: Path) -> None:
    """``locales_extra`` is settings-driven: the policy reads the field, not a guess."""
    catalogue = tmp_path / "de" / "LC_MESSAGES"
    catalogue.mkdir(parents=True)
    (catalogue / "messages.po").write_text('msgid ""\nmsgstr ""\n', encoding="utf-8")

    settings = ConsoleSettings(locales_extra=str(tmp_path))
    policy = ConsoleLocales.policy(settings)

    assert "de" in policy.available
    assert policy.catalog("de-DE") == "de"


def test_every_catalogue_covers_the_templates() -> None:
    wanted = _msgids()

    assert wanted
    for locale in ("zh_CN", "ar", "fr", "ru", "es"):
        assert not wanted - _catalogue(locale), locale


class _PseudoTranslations:
    """A fake catalogue that marks every msgid it is asked for."""

    OPEN = "\u27e6"
    CLOSE = "\u27e7"

    def gettext(self, message: str) -> str:
        return f"{self.OPEN}{message}{self.CLOSE}"

    def ngettext(self, singular: str, plural: str, count: int) -> str:
        message = singular if count == 1 else plural
        return f"{self.OPEN}{message}{self.CLOSE}"


async def test_a_pseudo_language_leaves_no_bare_msgid(tmp_path: Path, monkeypatch: object) -> None:
    monkeypatch.setattr(  # type: ignore[attr-defined]
        Translations, "load", staticmethod(lambda locale: _PseudoTranslations())
    )
    written = await PreviewPages().render(tmp_path, locales=("en",))

    assert written
    for path in written:
        text = re.sub(r"<[^>]+>", " ", path.read_text(encoding="utf-8"))
        marked = re.sub(r"\u27e6[^\u27e7]*\u27e7", " ", text)
        for msgid in _msgids():
            if len(msgid) <= 3 or msgid in TRIVIAL or "%" in msgid:
                continue
            # Whole words only: a data value may contain an msgid as a
            # substring without being untranslated text.
            word = re.compile(r"(?<![\w])" + re.escape(msgid) + r"(?![\w])")
            assert not word.search(marked), f"{path.name}: {msgid!r} is not translated"
