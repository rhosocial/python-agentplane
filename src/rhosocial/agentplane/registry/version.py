# src/rhosocial/agentplane/registry/version.py

"""A version an application reports, and the tolerant reading of it.

Manifests must state semver, but the value is written by a build whose native
tooling may be PEP 440 (``1.0.0.dev1``) or may prefix a ``v``. A consumer that
insists on one spelling would reject honest applications, so the reader
normalises the common forms once and compares from there.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import total_ordering

_CORE = re.compile(r"^(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)$")
#: PEP 440's markers, mapped to their semver position. They only apply to a
#: value that carries no hyphen yet, so reading a normalised value again leaves
#: it alone.
_PEP440 = (
    (re.compile(r"\.dev(?P<n>\d+)$"), r"-dev\g<n>"),
    (re.compile(r"rc(?P<n>\d+)$"), r"-rc\g<n>"),
    (re.compile(r"a(?P<n>\d+)$"), r"-a\g<n>"),
    (re.compile(r"b(?P<n>\d+)$"), r"-b\g<n>"),
    (re.compile(r"\.post(?P<n>\d+)$"), r"+post\g<n>"),
)

#: A value that already looks like semver: three numbers and an optional tail.
_SEMVER = re.compile(r"^\d+\.\d+\.\d+([-+].*)?$")


class ManifestVersionError(ValueError):
    """The value is not a version this platform can read."""


def _identifier_key(identifier: str) -> tuple[int, object]:
    """Order one prerelease identifier: numbers first, numerically (semver)."""
    return (0, int(identifier)) if identifier.isdigit() else (1, identifier)


@total_ordering
@dataclass(frozen=True)
class AppVersion:
    """A comparable version: numbers, then prerelease, then build metadata."""

    major: int
    minor: int
    patch: int
    #: ``alpha``-style identifiers; empty for a release.
    prerelease: tuple[str, ...] = ()
    #: Build metadata; it does not take part in ordering.
    build: str = field(default="", compare=False)

    @classmethod
    def parse(cls, raw: object) -> AppVersion:
        """Read a version string, normalising the forms builds actually emit.

        Accepted: ``1.2.3``, ``v1.2.3``, ``1.2.3-rc1``, ``1.2.3+build``,
        ``1.0.0.dev1`` (PEP 440), ``1.0.0a1`` / ``b1`` / ``rc1`` / ``1.0.0.post1``.
        """
        text = str(raw or "").strip()
        if not text:
            raise ManifestVersionError("a version is required")
        if text[:1] in ("v", "V"):
            text = text[1:]
        if "-" not in text:
            for pattern, replacement in _PEP440:
                if pattern.search(text):
                    text = pattern.sub(replacement, text)
                    break
        if not _SEMVER.match(text):
            raise ManifestVersionError(f"not a semver version: {raw!r}")

        core, _, remainder = text.partition("-")
        build = ""
        if "+" in remainder:
            remainder, _, build = remainder.partition("+")
        elif "+" in core:
            core, _, build = core.partition("+")
        numbers = _CORE.match(core)
        if numbers is None:
            raise ManifestVersionError(f"not a semver version: {raw!r}")
        prerelease = tuple(part for part in remainder.split(".") if part)
        return cls(
            major=int(numbers.group("major")),
            minor=int(numbers.group("minor")),
            patch=int(numbers.group("patch")),
            prerelease=prerelease,
            build=build,
        )

    def _order_key(self) -> tuple[object, ...]:
        """Sort key: a prerelease precedes its release, numbers compare as numbers."""
        if self.prerelease:
            tag: tuple[object, ...] = (0, tuple(_identifier_key(p) for p in self.prerelease))
        else:
            tag = (1, ())
        return (self.major, self.minor, self.patch, tag)

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, AppVersion):
            return NotImplemented
        return self._order_key() < other._order_key()

    def __str__(self) -> str:
        """The canonical semver spelling, without a leading ``v``."""
        text = f"{self.major}.{self.minor}.{self.patch}"
        if self.prerelease:
            text += "-" + ".".join(self.prerelease)
        if self.build:
            text += "+" + self.build
        return text
