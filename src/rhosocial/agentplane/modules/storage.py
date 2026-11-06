# src/rhosocial/agentplane/modules/storage.py

"""The storage seam: what the framework asks of persistence, nothing more.

The framework never touches the ORM (activerecord stays external, bound by
convention). Applications register a :class:`StorageModule` that answers the
three questions every shell needs -- a per-coroutine connection scope, a
readiness ping, and a one-shot schema state -- and every shell interrogates
only that surface.

Scope discipline transplanted from the tracker: the pool belongs to the
application's storage implementation; the *scope* is the framework's
contract. A request opens one scope (``connection()``), and everything the
request does resolves through it -- REST middleware and the CLI wrapper each
open one; probes are exempt, so liveness cannot be starved by a saturated
pool (v0 frozen-surface).
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass

from ..core.errors import ValidationError

#: PG identifies are capped at 63 bytes; the prefix must leave room for the
#: table names an application appends to it. Lowercase + underscore only
#: (inherited from the sealed authserver's naming iron rule).
_PREFIX_RE = re.compile(r"^[a-z][a-z0-9_]*$")
MAX_PREFIX_BYTES = 63


class TablePrefix(str):
    """A validated table-name prefix, e.g. ``"sm_"``, ``"cm_"`` or ``""``.

    An empty prefix is legal and means "no namespace"; everything else must
    match ``^[a-z][a-z0-9_]*$`` and stay within :data:`MAX_PREFIX_BYTES`.
    """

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

    ``decides_readiness`` is always ``False`` here on purpose: creating
    tables is init/upgrade's job and draining traffic cannot create them;
    the readiness probe only answers "can this instance answer now".
    """

    missing_tables: tuple[str, ...] = ()
    not_applicable: bool = False

    @property
    def decides_readiness(self) -> bool:
        return False

    def as_dict(self) -> dict[str, object]:
        """The wire shape /readyz shares."""
        return {
            "missing_tables": list(self.missing_tables),
            "not_applicable": self.not_applicable,
            "decides_readiness": self.decides_readiness,
        }


class StorageModule(ABC):
    """What an application plugs in for persistence.

    Implementations own drivers, pools and credentials; the framework only
    knows the method shapes below. Typical implementation: the tracker's
    database object whose ``connection()`` publishes one pooled backend on
    a ``ContextVar`` every model resolves.
    """

    prefix: TablePrefix

    @abstractmethod
    def connection(self) -> AbstractAsyncContextManager[object | None]:
        """Open one connection scope: every op inside resolves to one handle.

        Managed by middleware (REST: one per request, probes exempt) or by
        the caller (CLI commands, startup assembly). What it yields is the
        implementation's business.
        """

    @abstractmethod
    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        """One short round trip answering "can I answer right now".

        Readiness executes exactly one ping with a tight budget; a failure
        is answered 503 and means "drain", never "restart".
        """

    @abstractmethod
    def schema_state(self) -> SchemaState:
        """Snapshot of missing tables, checked once at startup."""


class NullStorage(StorageModule):
    """The no-database answer: scope is a no-op, ping is vacuously true.

    For services and tests that keep no backing store. Honest by
    construction: ``not_applicable`` is part of the schema state, not a
    fabricated "all tables present".
    """

    def __init__(self) -> None:
        self.prefix = TablePrefix("")

    def connection(self) -> AbstractAsyncContextManager[object | None]:
        @asynccontextmanager
        async def _null() -> AsyncIterator[None]:
            yield None

        return _null()

    async def ping(self, timeout_seconds: float = 2.0) -> bool:
        return True

    def schema_state(self) -> SchemaState:
        return SchemaState(not_applicable=True)
