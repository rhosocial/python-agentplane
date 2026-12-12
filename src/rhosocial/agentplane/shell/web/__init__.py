# src/rhosocial/agentplane/shell/web/__init__.py

"""Web shell: SSR safety pages, CSRF glue, per-track Flask/FastAPI adapters.

Shared here: templates and pure rendering helpers. ``flask.py`` and
``fastapi.py`` never import each other, and the page logic is paired per track
because the delegated store is.
"""
