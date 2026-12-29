# src/rhosocial/agentplane/admin/command.py

"""The operator command line as one typed value.

``argparse`` hands back a ``Namespace`` whose attributes depend on the
subcommand, so a track module that read it directly would be probing for
options its own command does not have. This module reads the namespace once and
hands both track modules the same typed object.

Track-neutral: it imports neither ``admin/sync.py`` nor ``admin/async_.py``.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass

#: The dev server's defaults, shared by the parser and the typed command.
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8000
DEFAULT_LOG_LEVEL = "info"


@dataclass(frozen=True)
class AdminCommand:
    """One parsed ``agentplane-admin`` invocation.

    Only ``name`` is always present. The dev-server options exist for
    ``runserver`` and keep the parser's defaults; ``json`` exists for the
    inventory commands and is false otherwise.
    """

    name: str
    json: bool = False
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    log_level: str = DEFAULT_LOG_LEVEL

    @classmethod
    def from_namespace(cls, namespace: argparse.Namespace) -> AdminCommand:
        """Read one parsed command into typed fields."""
        values = vars(namespace)
        return cls(
            name=str(values["command"]),
            json=bool(values.get("json", False)),
            host=str(values.get("host", DEFAULT_HOST)),
            port=int(values.get("port", DEFAULT_PORT)),
            log_level=str(values.get("log_level", DEFAULT_LOG_LEVEL)),
        )
