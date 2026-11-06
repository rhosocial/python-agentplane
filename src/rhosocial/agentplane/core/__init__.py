# src/rhosocial/agentplane/core/__init__.py

"""Core: settings, build stamp, domain errors, lifecycle and the composition
root. Deliberately HTTP-free -- importing ``rhosocial.agentplane.core`` must
not pull FastAPI in."""

from .build import BUILT_AT_ENV, NUMBER_ENV, REVISION_ENV, BuildInfo, build_info
from .container import AppContainer
from .errors import (
    AgentplaneError,
    DuplicateObject,
    NotFound,
    PermissionDenied,
    RateLimited,
    StateConflict,
    StorageUnavailable,
    Unauthenticated,
    ValidationError,
)
from .lifecycle import StorageLifecycle
from .settings import load_dotenv, settings_from_env

__all__ = [
    "AgentplaneError",
    "AppContainer",
    "BUILT_AT_ENV",
    "BuildInfo",
    "DuplicateObject",
    "NotFound",
    "NUMBER_ENV",
    "PermissionDenied",
    "REVISION_ENV",
    "RateLimited",
    "StateConflict",
    "StorageLifecycle",
    "StorageUnavailable",
    "Unauthenticated",
    "ValidationError",
    "build_info",
    "load_dotenv",
    "settings_from_env",
]
