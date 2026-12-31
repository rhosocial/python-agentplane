# apps/console/src/rhosocial/agentplane_console/models/impl/postgres/migration.py

"""The console's schema steps, as an ordered declaration.

The console owns exactly one table and keeps **no applied-version history**:
the guard is the introspector (see ``models/provisioning.py``), which answers
"already present" instead of writing a row. So this module declares the order a
deployment runs, and nothing more -- no history table, no migrator, no version
arithmetic.

Each step names one expression twice on purpose: ``expression`` is the dotted
name the backend CLI resolves in a deployment, and ``statement`` is the same
function in process, so ``agentplane-console db init`` and a hand-run CLI
command cannot drift. A second table is one more step; a change to an applied
table would be a new step, never an edit of this one.

PostgreSQL is the one implemented vendor today; a second database is a sibling
package next to this one and declares its own steps.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from .schema import TABLE_NAME, system_settings

#: The module a deployment resolves the named queries from.
SCHEMA_MODULE = "rhosocial.agentplane_console.models.impl.postgres.schema"


@dataclass(frozen=True)
class SystemSettingStep:
    """One deployment step: the table it creates and the query that spells it."""

    version: int
    name: str
    table: str
    expression: str
    statement: Callable[[Any], Any]


#: The ordered steps a deployment applies, one per console-owned table.
MIGRATIONS: tuple[SystemSettingStep, ...] = (
    SystemSettingStep(
        version=1,
        name="the console's settings table",
        table=TABLE_NAME,
        expression=f"{SCHEMA_MODULE}.system_settings",
        statement=system_settings,
    ),
)


__all__ = ["MIGRATIONS", "SCHEMA_MODULE", "SystemSettingStep"]
