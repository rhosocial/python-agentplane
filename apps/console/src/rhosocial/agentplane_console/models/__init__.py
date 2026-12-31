# apps/console/src/rhosocial/agentplane_console/models/__init__.py

"""The console's ActiveRecord side: one record, one codec, one typed store.

This is the family's layout for a database-facing half:

- :mod:`.system_settings` -- the row (``AsyncSystemSetting``), the secret codec,
  the typed store (``ConfigStore``) and the pydantic-settings source that reads
  it. Dialect-neutral: the same on every database.
- :mod:`.provisioning` -- the deployment seam that applies the declared steps to
  one backend, once.
- :mod:`.impl` -- ``impl/<vendor>/`` owns one database's spelling (named queries
  and the ordered migration list). PostgreSQL is the one implemented today; a
  second database is a sibling package, selected explicitly through
  :class:`SchemaVendors`, never guessed.

The facade stays dialect-neutral on purpose: it does not import
``impl.postgres``, so naming a different vendor never drags the PostgreSQL
package in.
"""

from __future__ import annotations

from .impl import SUPPORTED, SchemaVendors
from .provisioning import SchemaModules, SchemaProvisioner
from .system_settings import (
    AsyncSystemSetting,
    ConfigEntry,
    ConfigStore,
    ProviderSettingsSource,
    SecretCodec,
    SecretUnavailableError,
    SystemSetting,
)

__all__ = [
    "SUPPORTED",
    "AsyncSystemSetting",
    "ConfigEntry",
    "ConfigStore",
    "ProviderSettingsSource",
    "SchemaModules",
    "SchemaProvisioner",
    "SchemaVendors",
    "SecretCodec",
    "SecretUnavailableError",
    "SystemSetting",
]
