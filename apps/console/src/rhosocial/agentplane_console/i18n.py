# apps/console/src/rhosocial/agentplane_console/i18n.py

"""The console's six languages, resolved the way the rest of the platform does.

Chinese is delivered as modern simplified Chinese only: every Chinese variant
maps to ``zh_CN``. Near languages map explicitly (Portuguese to Spanish, Ukrainian
to Russian, Persian to Arabic); an unrelated language falls back to English.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

LOCALES_DIR = Path(__file__).resolve().parent / "locales"

#: The six UN working languages, in the order the switcher shows them.
LANGUAGES: tuple[tuple[str, str], ...] = (
    ("en", "English"),
    ("zh_CN", "简体中文"),
    ("ar", "العربية"),
    ("fr", "Français"),
    ("ru", "Русский"),
    ("es", "Español"),
)
DEFAULT_LOCALE = "en"
LOCALE_COOKIE = "RHOSOCIAL_LOCALE"

_NATIVE_PRIMARY = {"en", "zh", "ar", "fr", "ru", "es"}
_NEAR = {
    "pt": "es",
    "gl": "es",
    "ca": "es",
    "uk": "ru",
    "be": "ru",
    "fa": "ar",
    "ur": "ar",
}


class LocaleChoice:
    """Normalise one language tag, and resolve what a request prefers."""

    @classmethod
    def normalize(cls, tag: str | None) -> str | None:
        """The supported catalogue for ``tag``, or ``None`` when none matches."""
        text = str(tag or "").strip().replace("_", "-").lower()
        if not text:
            return None
        primary = text.split("-", 1)[0]
        if primary == "zh":
            return "zh_CN"
        if primary in _NATIVE_PRIMARY:
            return primary if primary != "zh" else "zh_CN"
        return _NEAR.get(primary)

    @classmethod
    def resolve(cls, cookie: str | None, accept_language: str | None) -> str:
        """Cookie first, then the header's ordered preferences, then English."""
        chosen = cls.normalize(cookie)
        if chosen:
            return chosen
        for item in str(accept_language or "").split(","):
            tag = item.split(";", 1)[0].strip()
            chosen = cls.normalize(tag)
            if chosen:
                return chosen
        return DEFAULT_LOCALE


class Translations:
    """Load one catalogue lazily; a missing catalogue renders the source string.

    The package ships ``.po`` files, so the catalogue is compiled to an in-memory
    ``.mo`` image at load time: development needs no build step, and a deployment
    may switch to precompiled files later without changing callers.
    """

    @staticmethod
    def load(locale: str) -> Any:
        import gettext
        from io import BytesIO

        from babel.messages.mofile import write_mo
        from babel.messages.pofile import read_po

        path = LOCALES_DIR / locale / "LC_MESSAGES" / "messages.po"
        try:
            with path.open("rb") as stream:
                catalog = read_po(stream)
                image = BytesIO()
                write_mo(image, catalog)
                image.seek(0)
            return gettext.GNUTranslations(image)
        except Exception:  # noqa: BLE001 - a catalogue must never break a page
            return gettext.NullTranslations()
