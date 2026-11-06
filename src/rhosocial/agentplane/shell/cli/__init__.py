# src/rhosocial/agentplane/shell/cli/__init__.py

"""CLI shell: the protocol face for humans and pipelines.

Registry + runner transplanted from the tracker's verified shape: commands
declare themselves, each async command runs one event loop; storage-backed
commands run inside exactly one connection scope."""

from .main import CliShell, Command, json_result

__all__ = ["CliShell", "Command", "json_result"]
