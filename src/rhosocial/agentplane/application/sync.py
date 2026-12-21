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
from ..surfaces.contract import SurfaceManifest, manifest_for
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
    _manifest: SurfaceManifest = field(init=False, repr=False, default_factory=SurfaceManifest)

    def __post_init__(self) -> None:
        surfaces = MappingProxyType(dict(self.surfaces))
        by_id = validate_mounted(self.actions, surfaces, "sync")
        object.__setattr__(self, "surfaces", surfaces)
        object.__setattr__(self, "_by_id", dict(by_id))
        object.__setattr__(
            self, "_manifest", manifest_for(mounted.spec for mounted in self.actions)
        )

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

    def surface_manifest(self) -> SurfaceManifest:
        """Which action is bound to which surface, and which answers unsupported."""
        return self._manifest

    # --- shell seams (A0.2/A0.3 implement the bodies) ---------------------

    def mount_rest(self, app: Any, *, probes: bool = True, readiness: Any = None) -> None:
        from ..shell.rest.flask import mount

        mount(self, app, probes=probes, readiness=readiness)

    def mount_cli(self, shell: Any) -> None:
        shell.register(self)

    def mount_web(self, app: Any, *, delegated: Any = None, csrf: Any = None) -> None:
        from ..shell.web.flask import mount

        mount(self, app, delegated=delegated, csrf=csrf)

    def mount_mcp(self, server: Any) -> None:
        raise TypeError("MCP is an async-only shell; use AsyncApplication.mount_mcp")

    def forwarder(self, *, surface: str | None = None) -> SurfaceForwarder:
        """A forwarder for delegated-link targets, dispatching through Surfaces."""
        return SurfaceForwarder(self, surface=surface)


class SurfaceForwarder:
    """Run a redeemed link's target action through ``Application.dispatch``.

    The target gets a fresh context (new input, no raw credential) that keeps
    identity, trace id, resources and transport facts, so its own Surface
    (access, audit, logging) is applied exactly once.
    """

    def __init__(self, application: Application, *, surface: str | None = None) -> None:
        self._application = application
        self._surface = surface

    def forward(self, target: str, ctx: ActionContext, params: Any) -> V:
        target_ctx = ActionContext(
            identity=ctx.identity,
            input=params,
            trace_id=ctx.trace_id,
            resources=dict(ctx.resources),
            transport=dict(ctx.transport),
        )
        return self._application.dispatch(target, target_ctx, surface=self._surface)
