# apps/console/src/rhosocial/agentplane_console/i18n.py

"""The console's languages: the framework's policy over its own catalogues.

Negotiation, normalisation and direction are not the console's own rules --
``LocalePolicy`` decides them for every default application. This module only
names where the catalogues live and how a deployment's settings become a
policy.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rhosocial.agentplane.core.locale import LocalePolicy

from .settings import ConsoleSettings

LOCALES_DIR = Path(__file__).resolve().parent / "locales"
LOCALE_COOKIE = "RHOSOCIAL_LOCALE"

#: The packaged name of the Chinese catalogue (the policy's default is 中文).
CHINESE_LABEL = "简体中文"


class ConsoleLocales:
    """Build the language policy for one deployment."""

    @classmethod
    def policy(cls, settings: ConsoleSettings | None) -> LocalePolicy:
        """Packaged catalogues first, then any extra directories.

        ``<BRAND>_CONSOLE_LOCALES_EXTRA`` is a comma-separated list of
        directories in the same shape as ``locales/``; a code found in both is
        overridden by the extra one, so a deployment can correct a translation
        without a new release. ``locale.json`` beside a catalogue names the
        language and may declare it right-to-left.

        ``settings=None`` means "the defaults", which is what a catalogue
        completeness check needs: it asks about the shipped set, not a
        deployment's overrides.
        """
        values = settings if settings is not None else ConsoleSettings()
        extras = [part.strip() for part in values.locales_extra.split(",") if part.strip()]
        return LocalePolicy.discover(
            [LOCALES_DIR, *extras],
            mode=values.locale_mode,
            default=values.locale_default,
            fixed=values.locale,
            cookie=LOCALE_COOKIE,
        )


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
