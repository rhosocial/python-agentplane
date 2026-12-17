# src/rhosocial/agentplane/deploy/__init__.py

"""Deployment adapters: the only place the library touches the environment.

The core takes configuration as objects; an entry point starting a process has
to obtain them from somewhere, and on a server that somewhere is the
environment. Everything that reads it lives here, so a guard can assert that
no other module does.
"""

from .settings import EnvironmentSettings, load_dotenv, settings_from_env

__all__ = ["EnvironmentSettings", "load_dotenv", "settings_from_env"]
