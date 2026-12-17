# examples/service_desk/__init__.py

"""Enterprise service desk: a reference application over all four shells.

One set of Actions (expense list / create / decide, plus the HR offboarding
webhook) is assembled once and reached through REST, Web, CLI and MCP. See
``README.md`` for what the example proves and which trade-offs are deliberate.
"""

from .app import ServiceDeskApp, main

__all__ = ["ServiceDeskApp", "main"]
