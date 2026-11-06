# src/rhosocial/agentplane/core/build.py

"""Which build is answering: the commit, the build number, the build time.

``__version__`` is a constant in the source tree, so two deployments of the
same source answer identically and neither can tell "am I running the
commit I pushed ten minutes ago?". Image builds stamp three facts into the
environment (fed by the publishing workflow); this module reads them back
for the readiness probes and every build block.

Nothing here is required. A checkout running under pytest, or an image built
without the build arguments, reports ``None`` for every field and every
surface shows that null rather than inventing a value -- "not stamped" is
an answer, a fabricated one is not (v0 frozen-surface).
"""

from __future__ import annotations

import os
from dataclasses import dataclass

#: The commit the deployment was built from (publishing workflow argument).
REVISION_ENV = "AP_BUILD_REVISION"
#: The CI build number, as a plain string to keep the shape uniform.
NUMBER_ENV = "AP_BUILD_NUMBER"
#: When the image was built (ISO-8601 string decided by the publisher).
BUILT_AT_ENV = "AP_BUILD_BUILT_AT"


@dataclass(frozen=True)
class BuildInfo:
    """The three stampable facts about the running build."""

    revision: str | None
    number: str | None
    built_at: str | None

    @property
    def short_revision(self) -> str | None:
        """First eight hex chars of the revision, or ``None``."""
        return self.revision[:8] if self.revision else None

    def as_dict(self) -> dict[str, str | None]:
        """The wire shape every probe and status surface shares."""
        return {
            "revision": self.revision,
            "short_revision": self.short_revision,
            "number": self.number,
            "built_at": self.built_at,
        }


def build_info() -> BuildInfo:
    """Read the stamp from the environment. Missing variables read as ``None``."""
    return BuildInfo(
        revision=os.environ.get(REVISION_ENV) or None,
        number=os.environ.get(NUMBER_ENV) or None,
        built_at=os.environ.get(BUILT_AT_ENV) or None,
    )
