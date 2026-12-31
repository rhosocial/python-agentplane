# apps/console/src/rhosocial/agentplane_console/schema/impl/__init__.py

"""One module per database the console's schema supports.

The console targets PostgreSQL only today
(:mod:`~rhosocial.agentplane_console.schema.impl.postgres`). A second database is
a sibling ``impl/<backend>.py`` that spells the same table in its own grammar;
the provisioning step picks the module by the connected backend's dialect and
refuses a backend it has no module for, rather than pretending another
backend's spelling exists.
"""
