# src/rhosocial/agentplane/__init__.py

"""Framework for the Agent Data Plane family.

agentplane turns services written in **Service-MVC-App** form (models /
views / controllers / adapters per protocol, assembled by a container) into
Agent Data Plane members. It provides the four shells (MCP / REST / Web /
CLI) over one identity semantic, the composition-root template, pluggable
extension modules and the architecture guard tests.

v0.1 harvests only shapes already verified in production by the
github-actions-tracker instance (baseline ``pre-agentplane`` on the tracker
repository). API surfaces marked *frozen-surface* are v0 API: deviations
discovered by U1 (the python-user app as first real consumer) go to the
deviation log as v0.x increments, they do not silently reshape v0.
"""

__all__ = ["__version__"]

__version__ = "0.1.0.dev1"
