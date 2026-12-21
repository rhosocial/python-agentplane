# src/rhosocial/agentplane/surfaces/contract.py

"""The typed surface manifest: every action, on every surface, bound or not.

A surface never silently skips an action.  If an action is reachable on at
least one surface, every other surface registers an explicit stub answering
:class:`~rhosocial.agentplane.errors.UnsupportedSurface` (``unsupported_surface``)
instead of letting the framework produce a 404 / unknown tool / unknown
command.  This module states that contract as data: the shells read it to
choose between the real binding and the stub, the documentation reads it to
say where an action lives, and tests read it instead of hard-coding names.

Stub addresses are reserved by the framework:

============  ===============================================================
surface       stub address
============  ===============================================================
``rest``      ``GET|POST /_agentplane/unsupported/rest/<token>``
``mcp``       tool ``unsupported__<token>``
``cli``       command ``unsupported <token>``
``web``       ``GET /_agentplane/unsupported/web/<token>``
============  ===============================================================

``<token>`` is :func:`surface_token` of the action id: every character outside
``[A-Za-z0-9_-]`` becomes ``_``.  The MCP row describes the tool channel; an
``McpResourceBinding`` is listed separately as ``mcp_resource`` because it is a
different address on the same surface.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from ..actions import ActionSpec
from ..errors import ValidationError

#: The four contracted surfaces, in manifest order.
SURFACES: tuple[str, ...] = ("rest", "cli", "mcp", "web")

#: Every address kind a spec can contribute, including the MCP resource.
CHANNELS: tuple[str, ...] = ("rest", "cli", "mcp", "mcp_resource", "web")

#: Path prefix reserved for unsupported REST/Web stubs.
UNSUPPORTED_PREFIX = "/_agentplane/unsupported"

#: Tool-name prefix reserved for unsupported MCP stubs.
MCP_STUB_PREFIX = "unsupported__"

#: Root CLI command reserved for unsupported stubs.
CLI_STUB_ROOT = "unsupported"

#: MCP tool names are capped by the SDK's tool-name contract.
_MCP_TOOL_MAX = 64
_UNSAFE = re.compile(r"[^A-Za-z0-9_-]")


def surface_token(action_id: str) -> str:
    """A stable token for an action id, usable in a URL, tool name or command."""
    token = _UNSAFE.sub("_", action_id).strip("_")
    return token or "action"


def mcp_stub_tool(action_id: str) -> str:
    """The reserved MCP tool name for an action without a tool binding."""
    return (MCP_STUB_PREFIX + surface_token(action_id))[:_MCP_TOOL_MAX]


@dataclass(frozen=True)
class SurfaceBinding:
    """One address on one surface, either the real binding or its stub."""

    channel: str
    stub: bool = False
    #: Route channels only: the path and the HTTP methods answering it.
    path: str = ""
    methods: tuple[str, ...] = ()
    #: Tool/command channels only: the name parts (tool name, command tuple).
    name: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.channel not in CHANNELS:
            raise ValidationError(
                f"unknown surface channel {self.channel!r}",
                details={"channel": self.channel, "known": list(CHANNELS)},
            )
        if self.path and not self.methods:
            raise ValidationError(f"surface entry {self.channel!r} has a path but no methods")
        if not self.path and not self.name:
            raise ValidationError(f"surface entry {self.channel!r} has no address")

    @property
    def entry(self) -> str:
        """Human-readable address, used by the manifest document."""
        if self.path:
            return f"{'|'.join(self.methods)} {self.path}"
        return " ".join(self.name)

    def as_dict(self) -> dict[str, Any]:
        return {
            "channel": self.channel,
            "entry": self.entry,
            "stub": self.stub,
        }


@dataclass(frozen=True)
class ActionSurfaces:
    """Every address one action has, on every surface."""

    action: str
    bindings: tuple[SurfaceBinding, ...] = ()

    def binding(self, channel: str) -> SurfaceBinding | None:
        for binding in self.bindings:
            if binding.channel == channel:
                return binding
        return None

    def bound(self, channel: str) -> bool:
        binding = self.binding(channel)
        return binding is not None and not binding.stub

    @property
    def exposed(self) -> bool:
        """Whether the action is reachable somewhere (a real binding exists)."""
        return any(not binding.stub for binding in self.bindings)

    def as_dict(self) -> dict[str, str]:
        return {
            binding.channel: f"{'unsupported' if binding.stub else 'bound'}: {binding.entry}"
            for binding in self.bindings
        }


@dataclass(frozen=True)
class SurfaceManifest:
    """The documented answer to "which actions are bound where?"."""

    actions: tuple[ActionSurfaces, ...] = ()

    def action(self, action_id: str) -> ActionSurfaces | None:
        for contract in self.actions:
            if contract.action == action_id:
                return contract
        return None

    def as_dict(self) -> dict[str, dict[str, str]]:
        return {contract.action: contract.as_dict() for contract in self.actions}


def _real_binding(spec: ActionSpec, channel: str) -> SurfaceBinding | None:
    if channel == "rest" and spec.rest is not None:
        return SurfaceBinding(
            channel="rest",
            path=spec.rest.path,
            methods=(spec.rest.method,),
        )
    if channel == "cli" and spec.cli is not None:
        return SurfaceBinding(channel="cli", name=tuple(spec.cli.command))
    if channel == "mcp" and spec.mcp is not None:
        return SurfaceBinding(channel="mcp", name=(spec.mcp.tool,))
    if channel == "mcp_resource" and spec.mcp_resource is not None:
        return SurfaceBinding(channel="mcp_resource", name=(spec.mcp_resource.uri,))
    if channel == "web" and spec.web is not None:
        return SurfaceBinding(
            channel="web",
            path=spec.web.path,
            methods=(spec.web.method,),
        )
    return None


def _stub_binding(spec: ActionSpec, surface: str) -> SurfaceBinding:
    token = surface_token(spec.id)
    if surface == "rest":
        return SurfaceBinding(
            channel="rest",
            stub=True,
            path=f"{UNSUPPORTED_PREFIX}/rest/{token}",
            methods=("GET", "POST"),
        )
    if surface == "cli":
        return SurfaceBinding(
            channel="cli",
            stub=True,
            name=(CLI_STUB_ROOT, token),
        )
    if surface == "mcp":
        return SurfaceBinding(channel="mcp", stub=True, name=(mcp_stub_tool(spec.id),))
    if surface == "web":
        return SurfaceBinding(
            channel="web",
            stub=True,
            path=f"{UNSUPPORTED_PREFIX}/web/{token}",
            methods=("GET",),
        )
    raise ValidationError(f"cannot stub unknown surface {surface!r}", details={"surface": surface})


def manifest_for(specs: Iterable[ActionSpec]) -> SurfaceManifest:
    """Build the bound/unsupported statement for *specs*.

    An action with no real binding anywhere is not exposed and gets no rows.
    Every exposed action gets one row per contracted surface: its real
    binding when it has one there, its reserved stub otherwise.  The MCP
    resource, when present, is appended as a separate channel.
    """
    contracts: list[ActionSurfaces] = []
    for spec in specs:
        real = {
            channel: binding
            for channel in CHANNELS
            if (binding := _real_binding(spec, channel)) is not None
        }
        if not real:
            continue
        bindings = [real.get(surface) or _stub_binding(spec, surface) for surface in SURFACES]
        if "mcp_resource" in real:
            bindings.append(real["mcp_resource"])
        contracts.append(ActionSurfaces(action=spec.id, bindings=tuple(bindings)))
    return SurfaceManifest(actions=tuple(contracts))
