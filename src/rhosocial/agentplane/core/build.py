# src/rhosocial/agentplane/core/build.py

"""The deployment build stamp, as plain values.

``__version__`` is a source-tree constant, so two deployments of the same
source answer identically. Image builds stamp three facts into the
environment; the deployment adapter reads them and hands the mapping here.
Missing values read as ``None`` -- "not stamped" is an answer, a fabricated
one is not.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

REVISION_ENV = "AP_BUILD_REVISION"
NUMBER_ENV = "AP_BUILD_NUMBER"
BUILT_AT_ENV = "AP_BUILD_BUILT_AT"


@dataclass(frozen=True)
class BuildInfo:
    revision: str | None
    number: str | None
    built_at: str | None

    @classmethod
    def from_mapping(cls, values: Mapping[str, Any] | None = None) -> BuildInfo:
        """The stamp carried by *values* (field names or the ``AP_BUILD_*`` names)."""
        values = values or {}
        return cls(
            revision=cls._read(values, "revision", REVISION_ENV),
            number=cls._read(values, "number", NUMBER_ENV),
            built_at=cls._read(values, "built_at", BUILT_AT_ENV),
        )

    @staticmethod
    def _read(values: Mapping[str, Any], field: str, variable: str) -> str | None:
        raw = values.get(field, values.get(variable))
        text = "" if raw is None else str(raw).strip()
        return text or None

    @property
    def short_revision(self) -> str | None:
        return self.revision[:8] if self.revision else None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "revision": self.revision,
            "short_revision": self.short_revision,
            "number": self.number,
            "built_at": self.built_at,
        }


def build_info(values: Mapping[str, Any] | None = None) -> BuildInfo:
    """The stamp for *values*; with no values, an unstamped deployment."""
    return BuildInfo.from_mapping(values)
