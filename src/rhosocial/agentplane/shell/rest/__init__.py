# src/rhosocial/agentplane/shell/rest/__init__.py

"""REST shell: FastAPI app factory, wire errors, identity middleware.

Harvested from the tracker's verified ``adapters/rest`` cross-section. One
call -- :func:`create_app` -- assembles lifespan, probes, identity, storage
scope and wire errors; the application hangs its routes on the returned app
with FastAPI decorators in place（裁定 1）."""

from .app import create_app

__all__ = ["create_app"]
