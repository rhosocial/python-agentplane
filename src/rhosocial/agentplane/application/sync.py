# src/rhosocial/agentplane/application/sync.py

"""Sync Application: assembly root for Flask/CLI/Web-sync shells.

Never imports ``application/async_.py`` or any async Action.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Any

from .. import __version__
from ..actions import ActionSpec
from ..context import ActionContext
from ..surfaces.sync import Surface
from ..views import V
from .base import default_resources, find_mounted, inventory, validate_mounted


@dataclass(frozen=True)
class MountedAction:
    """One action bound to a named sync Surface."""

    spec: ActionSpec
    surface: str


@dataclass(frozen=True)
class Application:
    """Sync assembly root. It registers shells; it never starts them."""

    title: str
    settings: Any
    container: Any
    actions: tuple[MountedAction, ...]
    surfaces: Mapping[str, Surface]
    version: str = __version__
    _by_id: dict[str, MountedAction] = field(init=False, repr=False, default_factory=dict)

    def __post_init__(self) -> None:
        surfaces = MappingProxyType(dict(self.surfaces))
        by_id = validate_mounted(self.actions, surfaces, "sync")
        object.__setattr__(self, "surfaces", surfaces)
        object.__setattr__(self, "_by_id", dict(by_id))

    def dispatch(
        self,
        action_id: str,
        ctx: ActionContext,
        *,
        surface: str | None = None,
    ) -> V:
        mounted = find_mounted(self._by_id, action_id)
        surface_name = surface or mounted.surface
        surface_obj = self.surfaces.get(surface_name)
        if surface_obj is None:
            from ..errors import ValidationError

            raise ValidationError(
                f"unknown surface {surface_name!r}",
                details={"surface": surface_name},
            )
        ctx.bind_action(mounted.spec)
        ctx.resources = {**default_resources(self.container), **ctx.resources}
        return surface_obj.invoke(mounted.spec.action.run, ctx)

    def inventory(self, protocol: str | None = None) -> list[dict[str, Any]]:
        return inventory(self.actions, protocol)

    # --- shell seams (A0.2/A0.3 implement the bodies) ---------------------

    def mount_rest(self, app: Any) -> None:
        from ..shell.rest.flask import mount

        mount(self, app)

    def mount_cli(self, shell: Any) -> None:
        shell.register(self)

    def mount_web(self, app: Any) -> None:
        raise NotImplementedError("Web shell lands in A1.2")

    def mount_mcp(self, server: Any) -> None:
        raise TypeError("MCP is an async-only shell; use AsyncApplication.mount_mcp")
