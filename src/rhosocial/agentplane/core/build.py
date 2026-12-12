# src/rhosocial/agentplane/core/build.py

"""Read the deployment build stamp from the environment.

``__version__`` is a source-tree constant, so two deployments of the same
source answer identically. Image builds stamp three facts into the environment;
this module reads them back for probes and status surfaces. Missing variables
read as ``None`` -- "not stamped" is an answer, a fabricated one is not.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

REVISION_ENV = "AP_BUILD_REVISION"
NUMBER_ENV = "AP_BUILD_NUMBER"
BUILT_AT_ENV = "AP_BUILD_BUILT_AT"


@dataclass(frozen=True)
class BuildInfo:
    revision: str | None
    number: str | None
    built_at: str | None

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


def build_info() -> BuildInfo:
    return BuildInfo(
        revision=os.environ.get(REVISION_ENV) or None,
        number=os.environ.get(NUMBER_ENV) or None,
        built_at=os.environ.get(BUILT_AT_ENV) or None,
    )
