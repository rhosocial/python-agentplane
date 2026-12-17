# src/rhosocial/agentplane/core/locale.py

"""Language choice as one value object, independent of any web framework.

Every surface that shows text to a person needs the same three answers: which
language to answer in, which translation catalogue that is, and which way the
page runs. Written once here they cannot drift between the console, the user
application and the tracker.

The policy has two modes. In ``auto`` the visitor's stored choice wins, then
their ``Accept-Language``, then the default. In ``fixed`` the deployment serves
exactly one language: no negotiation, no switcher, and a stored preference is
neither shown nor read.

One stored value, three views: the BCP 47 *tag* (``zh-CN``) is what a cookie
and ``Intl`` carry, the *catalogue* (``zh_CN``) is what gettext looks up, and
the *direction* is derived from the language.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

AUTO = "auto"
FIXED = "fixed"


@dataclass(frozen=True)
class LocalePolicy:
    """Which language to answer in, and how the page that carries it runs."""

    #: ``auto`` negotiates; ``fixed`` serves one language to everyone.
    mode: str = AUTO
    #: The fallback when nothing matches (always available).
    default: str = "en"
    #: The only language of a ``fixed`` deployment.
    fixed: str = "en"
    #: The languages that actually have a catalogue.
    available: frozenset[str] = frozenset({"en"})
    #: The languages written right to left.
    rtl: frozenset[str] = frozenset({"ar"})
    #: Language name overrides; the built-in names are the rest.
    labels: Mapping[str, str] = field(default_factory=dict)
    #: The cookie that carries an explicit choice.
    cookie: str = "RHOSOCIAL_LOCALE"

    #: The United Nations working languages, shipped by every default app.
    UN_LANGUAGES = ("en", "zh-CN", "ar", "fr", "ru", "es")

    #: Languages whose speakers read one of the six (explicit, not guessed).
    NEIGHBOURS = {
        "pt": "es",
        "gl": "es",
        "ca": "es",
        "uk": "ru",
        "be": "ru",
        "fa": "ar",
        "ur": "ar",
    }

    #: Languages written right to left.
    RTL_LANGUAGES = frozenset({"ar", "he", "fa", "ur"})

    #: Each language's own name; a catalogue may override it.
    NAMES = {
        "en": "English",
        "zh-CN": "简体中文",
        "ar": "العربية",
        "fr": "Français",
        "ru": "Русский",
        "es": "Español",
    }

    # --- construction -------------------------------------------------------

    @classmethod
    def from_values(
        cls,
        values: Mapping[str, Any],
        *,
        available: Sequence[str] | None = None,
        labels: Mapping[str, str] | None = None,
        rtl: Sequence[str] | None = None,
        cookie: str = "RHOSOCIAL_LOCALE",
    ) -> LocalePolicy:
        """A policy from a settings mapping (``locale_mode``, ``locale``, ...)."""
        mode = str(values.get("locale_mode") or AUTO).strip().lower()
        default = cls.canonical(str(values.get("locale_default") or "en")) or "en"
        fixed = cls.canonical(str(values.get("locale") or default)) or default
        discovered = {cls.canonical(tag) or "en" for tag in (available or ())}
        discovered.add(default)
        if fixed:
            discovered.add(fixed)
        return cls(
            mode=FIXED if mode == FIXED else AUTO,
            default=default,
            fixed=fixed,
            available=frozenset(discovered),
            rtl=frozenset(tag.lower() for tag in (rtl if rtl is not None else cls.RTL_LANGUAGES)),
            labels=dict(labels or {}),
            cookie=cookie,
        )

    @classmethod
    def discover(
        cls,
        directories: Sequence[str | Path],
        *,
        mode: str = AUTO,
        default: str = "en",
        fixed: str = "en",
        cookie: str = "RHOSOCIAL_LOCALE",
    ) -> LocalePolicy:
        """A policy over the catalogues found in *directories*.

        A catalogue is ``<dir>/<code>/LC_MESSAGES/messages.po``; an optional
        ``<dir>/<code>/locale.json`` (``{"name": ..., "direction": ...}``)
        describes the language itself, so a deployment adds one without code.
        Earlier directories win: the packaged catalogues come first, extras
        after, and an extra overrides a built-in name of the same code.
        """
        available: dict[str, None] = {}
        labels: dict[str, str] = {}
        rtl: set[str] = set(cls.RTL_LANGUAGES)
        for directory in directories:
            root = Path(directory)
            if not root.is_dir():
                continue
            for language in sorted(root.iterdir()):
                catalogue = language / "LC_MESSAGES" / "messages.po"
                if not catalogue.is_file():
                    continue
                tag = cls.canonical(language.name) or language.name
                available[tag] = None
                meta = language / "locale.json"
                if meta.is_file():
                    data = json.loads(meta.read_text(encoding="utf-8"))
                    if data.get("name"):
                        labels[tag] = str(data["name"])
                    if str(data.get("direction", "")).lower() == "rtl":
                        rtl.add(tag.lower())
        return cls.from_values(
            {"locale_mode": mode, "locale_default": default, "locale": fixed},
            available=tuple(available),
            labels=labels,
            rtl=sorted(rtl),
            cookie=cookie,
        )

    # --- one value, three views ---------------------------------------------

    @staticmethod
    def canonical(tag: str | None) -> str | None:
        """A tag in its comparable form (``zh-tw`` -> ``zh-TW``), or ``None``."""
        text = (tag or "").strip().replace("_", "-")
        if not text:
            return None
        parts = [part for part in text.split("-") if part]
        if not parts:
            return None
        primary = parts[0].lower()
        region = next(
            (part.upper() for part in parts[1:] if len(part) in (2, 3) and part.isalpha()),
            "",
        )
        return f"{primary}-{region}" if region else primary

    def match(self, tag: str | None) -> str | None:
        """The available language *tag* asks for, or ``None``."""
        canonical = self.canonical(tag)
        if canonical is None:
            return None
        primary = canonical.split("-")[0]
        if primary == "zh":
            # Only modern Chinese is delivered; every variant maps to it.
            wanted = "zh-CN"
        elif primary in self.NEIGHBOURS:
            wanted = self.NEIGHBOURS[primary]
        else:
            wanted = canonical

        if wanted in self.available:
            return wanted
        by_primary = sorted(
            tag for tag in self.available if tag.split("-")[0] == wanted.split("-")[0]
        )
        return by_primary[0] if by_primary else None

    def catalog(self, tag: str | None) -> str:
        """The gettext catalogue for *tag* (``zh-CN`` -> ``zh_CN``)."""
        matched = self.match(tag) or self.default
        return matched.replace("-", "_")

    def direction(self, tag: str | None) -> str:
        """``rtl`` for a right-to-left language, ``ltr`` otherwise."""
        canonical = self.canonical(tag) or self.default
        return "rtl" if canonical.split("-")[0] in self.rtl else "ltr"

    def html(self, tag: str | None) -> dict[str, str]:
        """The two attributes a page's root element carries."""
        resolved = self.match(tag) or self.default
        return {"lang": resolved, "dir": self.direction(resolved)}

    # --- negotiation --------------------------------------------------------

    def resolve(self, *, cookie: str | None = None, accept_language: str | None = None) -> str:
        """The language to answer in: cookie, then the header, then the default."""
        if self.mode == FIXED:
            return self.fixed
        chosen = self.match(cookie)
        if chosen is not None:
            return chosen
        for tag in self.order(accept_language):
            chosen = self.match(tag)
            if chosen is not None:
                return chosen
        return self.default

    @staticmethod
    def order(accept_language: str | None) -> tuple[str, ...]:
        """The header's tags, best first, by quality; ``q=0`` drops a tag."""
        entries: list[tuple[float, int, str]] = []
        for position, part in enumerate((accept_language or "").split(",")):
            pieces = part.strip().split(";")
            tag = pieces[0].strip()
            if not tag:
                continue
            quality = 1.0
            for parameter in pieces[1:]:
                name, _, value = parameter.partition("=")
                if name.strip().lower() == "q":
                    try:
                        quality = float(value.strip())
                    except ValueError:
                        quality = 1.0
            quality = min(max(quality, 0.0), 1.0)
            if quality == 0.0:
                continue
            entries.append((-quality, position, tag))
        entries.sort()
        return tuple(tag for _q, _p, tag in entries)

    # --- presentation -------------------------------------------------------

    def switcher(self) -> bool:
        """Whether the UI offers a language choice at all."""
        return self.mode == AUTO and len(self.available) > 1

    def name(self, tag: str) -> str:
        """A language's own name: override, built-in, then the tag itself."""
        return self.labels.get(tag) or self.NAMES.get(tag) or tag

    def languages(self) -> tuple[tuple[str, str], ...]:
        """The switcher's entries, the six UN languages first in their order."""
        ordered = [tag for tag in self.UN_LANGUAGES if tag in self.available]
        ordered += sorted(tag for tag in self.available if tag not in ordered)
        return tuple((tag, self.name(tag)) for tag in ordered)
