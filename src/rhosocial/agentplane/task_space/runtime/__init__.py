# src/rhosocial/agentplane/task_space/runtime/__init__.py

"""Track-neutral task-space runtime inputs.

Import the concrete track directly so that loading one never loads the other::

    from rhosocial.agentplane.task_space.runtime.sync import TaskSpaceRuntime
    from rhosocial.agentplane.task_space.runtime.async_ import AsyncTaskSpaceRuntime
"""

from __future__ import annotations

from .base import TaskOpenRequest

__all__ = ["TaskOpenRequest"]
