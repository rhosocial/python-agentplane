# src/rhosocial/agentplane/core/storage/base.py

"""Track-neutral storage value objects: table prefix and schema state.

Pure data and pure validation. The I/O seams (connection scope, ping) live in
``core/storage/sync.py`` and ``core/storage/async_.py``; those two never import
each other.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ...errors import ValidationError

_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]*$")
MAX_PREFIX_BYTES = 63


class TablePrefix(str):
    """A validated table-name prefix, e.g. ``"sm_"`` or ``""`` (no namespace)."""

    __slots__ = ()

    def __new__(cls, value: str) -> TablePrefix:
        value = str(value)
        if value and not _PREFIX_RE.match(value):
            raise ValidationError(
                f"table prefix {value!r} must match {_PREFIX_RE.pattern}",
                details={"prefix": value},
            )
        if len(value.encode("utf-8")) > MAX_PREFIX_BYTES:
            raise ValidationError(
                f"table prefix exceeds {MAX_PREFIX_BYTES} bytes",
                details={"prefix": value, "limit": MAX_PREFIX_BYTES},
            )
        return super().__new__(cls, value)


@dataclass(frozen=True)
class SchemaState:
    """One-shot schema view, computed at startup, attached to readiness.

    ``decides_readiness`` is always ``False``: creating tables is init/upgrade's
    job, and draining traffic cannot create them.
    """

    missing_tables: tuple[str, ...] = ()
    not_applicable: bool = False

    @property
    def decides_readiness(self) -> bool:
        return False

    def as_dict(self) -> dict[str, object]:
        return {
            "missing_tables": list(self.missing_tables),
            "not_applicable": self.not_applicable,
            "decides_readiness": self.decides_readiness,
        }
