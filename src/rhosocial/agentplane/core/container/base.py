# src/rhosocial/agentplane/core/container/base.py

"""Track-neutral container vocabulary.

Pure data and protocols only. The two tracks own their own Container class and
never import each other.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

#: A zero-arg factory that yields a backend handle (sync) or awaitable (async).
BackendFactory = Callable[[], Any]


def storage_or_none(storage: Any) -> Any | None:
    """Return ``None`` for the no-database storage so shells skip empty scopes.

    Duck-typed on the class name so the neutral module never imports either
    track's NullStorage.
    """
    if storage is None:
        return None
    if type(storage).__name__ in {"NullStorage", "AsyncNullStorage"}:
        return None
    return storage
