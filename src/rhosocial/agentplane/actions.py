# src/rhosocial/agentplane/actions.py

"""Protocol-neutral action declarations.

An Action is a standalone object (``Action`` / ``AsyncAction``); its metadata
lives in :class:`ActionSpec` only. There is deliberately no ``action_`` naming
convention and no reflection-based discovery: an action that has no spec cannot
be mounted.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol

from .errors import ValidationError
from .security.base import validate_scope

if TYPE_CHECKING:
    from .context import ActionContext

ActionId = str
Effect = Literal["read", "write", "external"]
CredentialMode = Literal["required", "optional", "none"]
Track = Literal["sync", "async"]

_SURFACES = frozenset({"rest", "cli", "mcp", "web"})
_EFFECTS = frozenset({"read", "write", "external"})
_CREDENTIALS = frozenset({"required", "optional", "none"})
_TRACKS = frozenset({"sync", "async"})
_HTTP_METHODS = frozenset({"GET", "POST", "PUT", "PATCH", "DELETE"})
_TOOL_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


class ActionRef(Protocol):
    """Structural protocol satisfied by ``Action`` and ``AsyncAction``.

    The track is declared on :attr:`ActionSpec.track`; the corresponding
    Application validates that the callable shape matches it.
    """

    def run(self, ctx: ActionContext) -> Any: ...


@dataclass(frozen=True)
class RestBinding:
    """How one action appears on an HTTP surface."""

    path: str
    method: str = "POST"
    status: int = 200
    tags: tuple[str, ...] = ()
    operation_id: str | None = None
    #: Hand the raw request bytes to the action as ``ctx.input`` (webhooks:
    #: the service parses the payload itself and the signature covers bytes).
    raw_body: bool = False
    #: Bounded body read; ``None`` keeps the framework's unbounded read.
    body_limit_bytes: int | None = None
    body_timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if not self.path:
            raise ValidationError("rest binding needs a non-empty path")
        if self.method not in _HTTP_METHODS:
            raise ValidationError(
                f"rest method {self.method!r} must be one of {sorted(_HTTP_METHODS)}"
            )
        if not 100 <= self.status <= 599:
            raise ValidationError(f"rest status {self.status!r} is outside 100..599")
        if self.body_limit_bytes is not None and self.body_limit_bytes <= 0:
            raise ValidationError("body_limit_bytes must be positive")
        if self.body_timeout_seconds is not None and self.body_timeout_seconds < 0:
            raise ValidationError("body_timeout_seconds must not be negative")


@dataclass(frozen=True)
class CliBinding:
    """How one action appears as a CLI command."""

    command: tuple[str, ...]
    help: str = ""
    exit_codes: Mapping[str, int] = field(default_factory=dict)
    #: Human-mode renderer for the action's V. JSON mode always prints the raw
    #: payload, so a renderer never changes machine output.
    render: Callable[[Any], str] | None = None

    def __post_init__(self) -> None:
        if not self.command or any(not part for part in self.command):
            raise ValidationError("cli binding needs a non-empty command tuple")


@dataclass(frozen=True)
class McpBinding:
    """How one action appears as an MCP tool."""

    tool: str
    title: str | None = None
    #: Full tool description shown to the model. Falls back to the spec summary.
    description: str | None = None
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None
    sensitive_fields: frozenset[str] = frozenset()

    def __post_init__(self) -> None:
        if not _TOOL_RE.match(self.tool):
            raise ValidationError(
                f"mcp tool {self.tool!r} must match {_TOOL_RE.pattern}",
                details={"tool": self.tool},
            )


@dataclass(frozen=True)
class WebBinding:
    """How one action appears as a web endpoint/form."""

    path: str
    method: str = "POST"
    template: str | None = None
    csrf: bool = True
    delegated: bool = False

    def __post_init__(self) -> None:
        if not self.path:
            raise ValidationError("web binding needs a non-empty path")
        if self.method not in _HTTP_METHODS:
            raise ValidationError(
                f"web method {self.method!r} must be one of {sorted(_HTTP_METHODS)}"
            )


@dataclass(frozen=True)
class McpResourceBinding:
    """How one action appears as an MCP resource (a URI template).

    The template's variables become the action's input mapping, so
    ``tracker://runs/{run_id}/status`` reaches the action as ``{"run_id": ...}``.
    """

    uri: str
    name: str | None = None
    title: str | None = None
    description: str | None = None
    mime_type: str | None = None

    def __post_init__(self) -> None:
        if not self.uri:
            raise ValidationError("mcp resource needs a non-empty uri template")


@dataclass(frozen=True)
class ActionSpec:
    """The single source of truth for one action.

    ``track`` is explicit. A sync Application accepts ``track="sync"`` only;
    an async Application accepts ``track="async"`` only. Neither track imports
    the other's Action class.
    """

    id: ActionId
    action: ActionRef
    track: Track
    summary: str = ""
    input: type[Any] | None = None
    output: type[Any] | None = None
    scopes: frozenset[str] = frozenset()
    effect: Effect = "read"
    idempotent: bool | None = None
    credential: CredentialMode = "required"
    surfaces: frozenset[str] = frozenset({"rest", "cli", "mcp", "web"})
    bounded: bool = False
    rest: RestBinding | None = None
    cli: CliBinding | None = None
    mcp: McpBinding | None = None
    mcp_resource: McpResourceBinding | None = None
    web: WebBinding | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.id, str) or not self.id.strip():
            raise ValidationError("action id must be a non-empty string")
        if not callable(getattr(self.action, "run", None)):
            raise ValidationError(f"action {self.id!r} has no callable run()")
        if self.track not in _TRACKS:
            raise ValidationError(f"action {self.id!r} has invalid track {self.track!r}")
        if self.effect not in _EFFECTS:
            raise ValidationError(f"action {self.id!r} has invalid effect {self.effect!r}")
        if self.credential not in _CREDENTIALS:
            raise ValidationError(
                f"action {self.id!r} has invalid credential mode {self.credential!r}"
            )
        if self.effect in {"write", "external"} and self.idempotent is None:
            raise ValidationError(
                f"action {self.id!r} is {self.effect!r} and must declare idempotent="
                "True/False explicitly"
            )
        if self.credential == "none" and self.scopes:
            raise ValidationError(
                f"action {self.id!r} is anonymous (credential='none') but declares scopes"
            )
        for scope in self.scopes:
            validate_scope(scope)
        if not self.surfaces <= _SURFACES:
            unknown = sorted(self.surfaces - _SURFACES)
            raise ValidationError(
                f"action {self.id!r} declares unknown surfaces: {unknown}",
                details={"action": self.id, "surfaces": unknown},
            )
        for name, binding in (
            ("rest", self.rest),
            ("cli", self.cli),
            ("mcp", self.mcp),
            ("mcp", self.mcp_resource),
            ("web", self.web),
        ):
            if binding is not None and name not in self.surfaces:
                raise ValidationError(
                    f"action {self.id!r} has a {name} binding but does not declare "
                    f"the {name!r} surface"
                )

    @property
    def is_idempotent(self) -> bool:
        """Read-only actions default to idempotent; writes must declare it."""
        return True if self.idempotent is None else self.idempotent

    def binding_for(self, protocol: str) -> Any:
        """The binding declared for one surface protocol, or ``None``.

        The declaration is the field set above, so the surface name selects a
        field directly instead of probing for it. An unknown name is a
        declaration error, not an empty answer.
        """
        if protocol == "rest":
            return self.rest
        if protocol == "cli":
            return self.cli
        if protocol == "mcp":
            return self.mcp
        if protocol == "web":
            return self.web
        raise ValidationError(f"unknown protocol {protocol!r}")

    def as_dict(self) -> dict[str, Any]:
        """Deterministic description used by ``Application.inventory()``."""
        return {
            "id": self.id,
            "track": self.track,
            "effect": self.effect,
            "scopes": sorted(self.scopes),
            "credential": self.credential,
            "bounded": self.bounded,
            "idempotent": self.is_idempotent,
            "surfaces": sorted(self.surfaces),
            "rest": asdict(self.rest) if self.rest is not None else None,
            "cli": asdict(self.cli) if self.cli is not None else None,
            "mcp": asdict(self.mcp) if self.mcp is not None else None,
            "mcp_resource": (asdict(self.mcp_resource) if self.mcp_resource is not None else None),
            "web": asdict(self.web) if self.web is not None else None,
        }
