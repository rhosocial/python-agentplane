# apps/console/src/rhosocial/agentplane_console/schema/__init__.py

"""The console's own tables, defined as named expressions per backend.

Schema creation is a deployment step, not something the running console does.
The DDL therefore lives in named-query modules -- plain ``dialect``-first
functions that return typed statements built on the dialect they are handed --
one module per backend:

- :mod:`rhosocial.agentplane_console.schema.postgres` -- the deployment.
- :mod:`rhosocial.agentplane_console.schema.sqlite` -- tests and local runs.

Applying them is the backend CLI's job::

    python -m rhosocial.activerecord.backend.impl.postgres named-expression \
        rhosocial.agentplane_console.schema.postgres.system_settings \
        --force <connection arguments>

Tests resolve the same definitions programmatically (``resolve_named_expression``
plus a backend execute), so the table is spelled once and every backend keeps
its own spelling of it: the PostgreSQL module uses ``SERIAL``, the SQLite one
``INTEGER PRIMARY KEY AUTOINCREMENT`` and ``IF NOT EXISTS``. A capability a
backend cannot express is left out of that backend's module and reported, never
papered over by a shared helper.

The console owns only ``system_settings``. The identity schema
(``rhosocial.user``) belongs to the identity application, which publishes its
own definitions.
"""

from __future__ import annotations

__all__: list[str] = []
