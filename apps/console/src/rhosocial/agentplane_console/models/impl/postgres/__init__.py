# apps/console/src/rhosocial/agentplane_console/models/impl/postgres/__init__.py

"""The PostgreSQL declarations of the console's own tables.

``schema`` owns the DDL named queries and ``migration`` owns the ordered steps a
deployment runs; the record and the typed store they serve are dialect-neutral
and live two levels up. A second database is a sibling package here and reuses
those neutral pieces.

``MIGRATIONS`` is re-exported from ``migration`` because the provisioner reads
the ordered list from the package a deployment named.
"""

from .migration import MIGRATIONS, SCHEMA_MODULE, SystemSettingStep
from .schema import TABLE_NAME, UNIQUE_COLUMNS, system_settings, system_settings_drop

__all__ = [
    "MIGRATIONS",
    "SCHEMA_MODULE",
    "TABLE_NAME",
    "UNIQUE_COLUMNS",
    "SystemSettingStep",
    "system_settings",
    "system_settings_drop",
]
