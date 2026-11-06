# src/rhosocial/agentplane/modules/__init__.py

"""Extension point protocols: the seams an application fills, the framework
never does. v0 ships the storage seam (connection scope + prefix discipline);
ProviderModule and FrontendModule arrive with their harvesting sources."""

from .storage import NullStorage, SchemaState, StorageModule, TablePrefix

__all__ = ["NullStorage", "SchemaState", "StorageModule", "TablePrefix"]
