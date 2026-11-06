# src/rhosocial/agentplane/core/container.py

"""The composition root contract: what a process builds once, and how it is
handed over.

Transplanted from the tracker's ``Container`` with its two deliberate entry
points:

* ``build`` -- assemble everything synchronously and stop. It is what a
  test, a script and every CLI command want: no ambient credentials are
  resolved, so nothing happens that cannot happen off a request path.
* ``start`` -- the one asynchronous step that needs a connection scope
  (the tracker reads its deployment credential there). A server shell calls
  it once at startup, inside ``storage.connection()``; a rotation that
  happens later in the store takes effect only on restart -- that is the
  documented trade.

A protocol shell receives a finished container; it never builds one and
never reaches for a process-wide one (v0 frozen-surface).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import TYPE_CHECKING, Any, ClassVar

from ..modules.storage import NullStorage, StorageModule

if TYPE_CHECKING:
    from ..security.identity import IdentityProvider
    from .lifecycle import StorageLifecycle


class AppContainer(ABC):
    """Base every application's Container extends.

    Wires an application must fill: ``settings``, ``storage`` (default:
    :class:`NullStorage`), ``identity`` (default: ``None`` = the REST shell
    serves unauthenticated; make it explicit, never accidental).
    """

    #: Still-serving-free metadata the REST shell stamps into probes.
    title: ClassVar[str] = "Agentplane service"

    settings: Any
    storage: StorageModule | None = None
    identity: IdentityProvider | None = None

    async def start(self) -> None:  # noqa: B027 -- optional hook, default no-op
        """The one async startup step, run inside a connection scope.

        Default: nothing. Override when startup must read the store (an
        ambient credential, cache warm-up); it runs exactly once per process.
        """

    async def stop(self) -> None:  # noqa: B027 -- optional hook, default no-op
        """Mirror of :meth:`start` at server shutdown. Default: nothing."""

    @classmethod
    @abstractmethod
    def build(cls) -> AppContainer:
        """Assemble settings/storage/identity sync. No I/O beyond dotenv."""

    def configure_rest(self, app: Any) -> None:  # noqa: B027
        """Register application routes; FastAPI decorators in place.

        This is裁定 1 of the extraction plan: v0 does not invent a second
        routing kernel; the app registers routes on the passed FastAPI app
        and the shell exports an auto-generated route inventory. Default:
        no routes (the app that serves only probes needs none).
        """

    @property
    def lifecycle(self) -> StorageLifecycle | None:
        """The init/upgrade provider, or ``None`` if storage has no schema."""
        return None


def storage_or_none(container: AppContainer) -> StorageModule | None:
    """Expose ``None`` for NullStorage so shells skip pointless scopes.

    A scope on NullStorage is a context-manager round trip with no content;
    returning ``None`` lets the REST middleware and CLI wrapper skip it.
    """
    if container.storage is None or isinstance(container.storage, NullStorage):
        return None
    return container.storage
