# src/rhosocial/agentplane/assist/mcp.py

"""MCP contracts: server declarations, discovery and the tool catalogue.

An MCP server is declared as data. A declaration never carries a secret: it
names environment variables (``env_names``, ``authorization_env``) whose values
are read at connection time by an integration module, not here. Discovery is a
port the application implements; assembling the catalogue turns one server's
failure into bounded data instead of an exception, so a broken server never
hides the tools of the others. The official ``mcp`` SDK lives in
``extras/mcp.py``; this module is stdlib-only.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

from ..errors import ConfigurationError, ValidationError
from .serialization import SCHEMA_VERSION, JsonShape
from .tools import TOOL_NAME_PATTERN, ToolSpec

#: Server names prefix every tool name, so they use the same safe alphabet.
SERVER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

#: A credential is referenced by variable name; a value is never a declaration.
ENV_NAME_PATTERN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

#: Everything outside the provider-safe alphabet is folded to an underscore.
UNSAFE_NAME_CHARS = re.compile(r"[^A-Za-z0-9_-]")

#: The shared budget of a flattened name (the provider-safe pattern's limit).
MAX_TOOL_NAME_CHARS = 64

#: Hex characters of the digest that replaces a truncated tail.
NAME_DIGEST_CHARS = 8

#: A raw tool name is a server's claim; this bounds what a declaration accepts.
MAX_RAW_TOOL_NAME_CHARS = 128

#: Failure summaries are data: one line, bounded, credentials scrubbed.
MAX_FAILURE_CHARS = 200


class McpTransport(str, Enum):
    """How a client reaches an MCP server."""

    STDIO = "stdio"
    STREAMABLE_HTTP = "streamable_http"
    SSE = "sse"

    @property
    def is_http(self) -> bool:
        """Whether the transport reaches the server over HTTP."""
        return self is not McpTransport.STDIO


@dataclass(frozen=True)
class McpServerSpec:
    """One declared MCP server.

    ``command``/``args`` describe a stdio server, ``url`` an HTTP one; which
    fields apply is decided by ``transport`` and checked in :meth:`validate`.
    ``env_names`` and ``authorization_env`` are references only: a declaration
    never stores a credential value.
    """

    name: str
    transport: McpTransport
    enabled: bool = True
    command: str | None = None
    args: tuple[str, ...] = ()
    url: str | None = None
    env_names: frozenset[str] = frozenset()
    authorization_env: str | None = None
    allowed_tools: frozenset[str] = frozenset()
    required_scope: str | None = None

    def __post_init__(self) -> None:
        if isinstance(self.args, str):
            raise ValidationError("mcp server args must be a sequence of arguments, not a string")
        if isinstance(self.env_names, str) or isinstance(self.allowed_tools, str):
            raise ValidationError("mcp server name sets must not be strings")
        object.__setattr__(self, "args", tuple(self.args))
        object.__setattr__(self, "env_names", frozenset(self.env_names))
        object.__setattr__(self, "allowed_tools", frozenset(self.allowed_tools))
        self.validate()

    def validate(self) -> None:
        """Cross-field checks: transport shape, safe names, references only."""
        if not isinstance(self.name, str) or not SERVER_NAME_PATTERN.match(self.name):
            raise ValidationError(f"mcp server name must match {SERVER_NAME_PATTERN.pattern}")
        if not isinstance(self.transport, McpTransport):
            raise ValidationError(
                f"mcp server transport must be an McpTransport, got {self.transport!r}"
            )
        if not isinstance(self.enabled, bool):
            raise ValidationError("mcp server enabled must be a boolean")
        if self.command is not None and not isinstance(self.command, str):
            raise ValidationError("mcp server command must be a string or None")
        if self.url is not None and not isinstance(self.url, str):
            raise ValidationError("mcp server url must be a string or None")
        for argument in self.args:
            if not isinstance(argument, str) or "\x00" in argument:
                raise ValidationError("mcp server args must be strings without NUL bytes")
        for env_name in self.env_names:
            if not isinstance(env_name, str) or not ENV_NAME_PATTERN.match(env_name):
                raise ValidationError("env_names entries must be environment variable names")
        if self.authorization_env is not None and (
            not isinstance(self.authorization_env, str)
            or not ENV_NAME_PATTERN.match(self.authorization_env)
        ):
            raise ValidationError("authorization_env must be an environment variable name")
        for tool_name in self.allowed_tools:
            if not isinstance(tool_name, str) or not tool_name:
                raise ValidationError("allowed_tools entries must be non-empty strings")
            if len(tool_name) > MAX_RAW_TOOL_NAME_CHARS:
                raise ValidationError(
                    f"allowed_tools entries exceed {MAX_RAW_TOOL_NAME_CHARS} characters"
                )
        if self.required_scope is not None and (
            not isinstance(self.required_scope, str) or not self.required_scope
        ):
            raise ValidationError("required_scope must be a non-empty string or None")
        if self.transport is McpTransport.STDIO:
            if not self.command:
                raise ConfigurationError("a stdio MCP server needs a command")
            if self.url is not None:
                raise ConfigurationError("a stdio MCP server must not carry a url")
        else:
            if self.command is not None:
                raise ConfigurationError(f"an {self.transport.value} MCP server has no command")
            if self.args:
                raise ConfigurationError(f"an {self.transport.value} MCP server has no args")
            if self.env_names:
                raise ConfigurationError(
                    f"an {self.transport.value} MCP server forwards no environment"
                )
            if self.url is None:
                raise ConfigurationError(f"an {self.transport.value} MCP server needs a url")
            self.validate_url()

    def validate_url(self) -> None:
        """The url is absolute http(s) and embeds no credentials."""
        url = self.url
        if url is None:
            raise ConfigurationError("mcp server url is missing")
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValidationError("mcp server url must be an absolute http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValidationError(
                "mcp server url must not embed credentials; use authorization_env"
            )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "name": self.name,
            "transport": self.transport.value,
            "enabled": self.enabled,
            "command": self.command,
            "args": list(self.args),
            "url": self.url,
            "env_names": sorted(self.env_names),
            "authorization_env": self.authorization_env,
            "allowed_tools": sorted(self.allowed_tools),
            "required_scope": self.required_scope,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> McpServerSpec:
        where = "mcp server spec"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "name",
                "transport",
                "enabled",
                "command",
                "args",
                "url",
                "env_names",
                "authorization_env",
                "allowed_tools",
                "required_scope",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            name=JsonShape.text(payload, "name", where=where),
            transport=McpTransport(JsonShape.text(payload, "transport", where=where)),
            enabled=JsonShape.boolean(payload, "enabled", where=where),
            command=JsonShape.optional_text(payload, "command", where=where),
            args=tuple(JsonShape.items(payload, "args", where=where)),
            url=JsonShape.optional_text(payload, "url", where=where),
            env_names=frozenset(JsonShape.items(payload, "env_names", where=where)),
            authorization_env=JsonShape.optional_text(payload, "authorization_env", where=where),
            allowed_tools=frozenset(JsonShape.items(payload, "allowed_tools", where=where)),
            required_scope=JsonShape.optional_text(payload, "required_scope", where=where),
        )


@dataclass(frozen=True)
class McpToolName:
    """A flattened ``server__tool`` name, safe for a model provider.

    Construct through :meth:`of`: it sanitises both halves, bounds the result
    to :data:`MAX_TOOL_NAME_CHARS` (a digest replaces a truncated tail) and
    resolves collisions against names already taken with ``_2``, ``_3`` …
    Given the same inputs and the same taken set the result is identical.
    """

    value: str

    def __post_init__(self) -> None:
        if not isinstance(self.value, str) or not TOOL_NAME_PATTERN.match(self.value):
            raise ValidationError(f"mcp tool name must match {TOOL_NAME_PATTERN.pattern}")

    @classmethod
    def of(
        cls,
        server: str,
        tool: str,
        *,
        existing: frozenset[str] = frozenset(),
    ) -> McpToolName:
        """The deterministic flattened name of ``tool`` on ``server``."""
        base = cls.sanitize(f"{server}__{tool}")
        candidate = cls.fit(base)
        attempt = 2
        while candidate in existing:
            candidate = cls.fit(base, suffix=f"_{attempt}")
            attempt += 1
        return cls(candidate)

    @staticmethod
    def sanitize(text: str) -> str:
        """Fold everything outside ``[A-Za-z0-9_-]`` to an underscore."""
        return UNSAFE_NAME_CHARS.sub("_", text)

    @staticmethod
    def fit(text: str, *, suffix: str = "") -> str:
        """Bound ``text + suffix``, replacing the cut tail with a short digest."""
        room = MAX_TOOL_NAME_CHARS - len(suffix)
        if len(text) <= room:
            return text + suffix
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()[:NAME_DIGEST_CHARS]
        keep = max(room - len(digest) - 1, 1)
        return text[:keep] + "-" + digest + suffix

    def to_json(self) -> dict[str, Any]:
        return {"schema_version": SCHEMA_VERSION, "value": self.value}

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> McpToolName:
        where = "mcp tool name"
        payload = JsonShape.fields(data, {"schema_version", "value"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(value=JsonShape.text(payload, "value", where=where))


@dataclass(frozen=True)
class McpToolDeclaration:
    """One tool as a server reported it, before flattening.

    ``name`` is the server's raw name; the provider-safe name is computed when
    the catalogue is projected to tool specs. ``input_schema`` is JSON-native
    data, never a framework type.
    """

    server: str
    name: str
    description: str = ""
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    required_scope: str | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.server, str) or not SERVER_NAME_PATTERN.match(self.server):
            raise ValidationError(f"mcp tool server must match {SERVER_NAME_PATTERN.pattern}")
        if not isinstance(self.name, str) or not self.name:
            raise ValidationError("mcp tool name must be a non-empty string")
        if len(self.name) > MAX_RAW_TOOL_NAME_CHARS:
            raise ValidationError(f"mcp tool name exceeds {MAX_RAW_TOOL_NAME_CHARS} characters")
        if any(ord(character) < 32 for character in self.name):
            raise ValidationError("mcp tool name must not contain control characters")
        if not isinstance(self.description, str):
            raise ValidationError("mcp tool description must be a string")
        if self.required_scope is not None and (
            not isinstance(self.required_scope, str) or not self.required_scope
        ):
            raise ValidationError("mcp tool required_scope must be a non-empty string or None")
        object.__setattr__(
            self,
            "input_schema",
            JsonShape.native(self.input_schema, where="mcp tool input_schema"),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "server": self.server,
            "name": self.name,
            "description": self.description,
            "input_schema": JsonShape.encode(self.input_schema),
            "required_scope": self.required_scope,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> McpToolDeclaration:
        where = "mcp tool declaration"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "server",
                "name",
                "description",
                "input_schema",
                "required_scope",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            server=JsonShape.text(payload, "server", where=where),
            name=JsonShape.text(payload, "name", where=where),
            description=JsonShape.text(payload, "description", where=where),
            input_schema=JsonShape.object(
                payload.get("input_schema"), where=f"{where}.input_schema"
            ),
            required_scope=JsonShape.optional_text(payload, "required_scope", where=where),
        )


@runtime_checkable
class McpDiscoveryPort(Protocol):
    """Lists the tools of one server; the application supplies an implementation.

    ``extras.mcp.SdkMcpDiscovery`` is the official-SDK implementation and
    fakes stand in for tests. A failure raises; the catalogue turns it into
    data. The method is asynchronous because every real implementation does
    I/O, and the MCP SDK itself only offers an asynchronous client.
    """

    async def list_tools(self, server: McpServerSpec) -> tuple[McpToolDeclaration, ...]: ...


@dataclass(frozen=True)
class McpCatalog:
    """Discovered MCP tools plus one failure summary per broken server.

    Failure is data: a server that cannot answer contributes a single bounded
    line and never hides the tools of the others. Summaries are flattened and
    scrubbed of URL userinfo and token-looking values before they are stored.
    """

    tools: tuple[McpToolDeclaration, ...] = ()
    failures: Mapping[str, str] = field(default_factory=dict)

    #: ``scheme://user:password@host`` keeps only the scheme.
    URL_USERINFO = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)[^/\s@]+@")

    #: ``Bearer <token>`` keeps the scheme word only.
    BEARER_TOKEN = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")

    #: ``token=…`` / ``api_key: …`` and friends keep the key only.
    KEYED_SECRET = re.compile(
        r"(?i)\b([A-Za-z0-9_-]*(?:token|secret|password|passwd|api[_-]?key|authorization)"
        r"[A-Za-z0-9_-]*)\s*[=:]\s*(?!bearer\b)([^\s,;&]+)"
    )

    def __post_init__(self) -> None:
        tools = tuple(self.tools)
        seen: set[tuple[str, str]] = set()
        for tool in tools:
            if not isinstance(tool, McpToolDeclaration):
                raise ValidationError(f"mcp catalogue tools must be declarations, got {tool!r}")
            key = (tool.server, tool.name)
            if key in seen:
                raise ValidationError(f"duplicate MCP tool {tool.server}__{tool.name}")
            seen.add(key)
        object.__setattr__(self, "tools", tools)
        failures: dict[str, str] = {}
        for server, summary in dict(self.failures).items():
            if not isinstance(server, str) or not server:
                raise ValidationError("mcp catalogue failure keys must be server names")
            if not isinstance(summary, str) or not summary.strip():
                raise ValidationError("mcp catalogue failure summaries must be non-empty strings")
            failures[server] = self.scrub(summary)
        object.__setattr__(self, "failures", failures)

    @staticmethod
    def scrub(text: str) -> str:
        """Flatten to one line, redact credentials and bound the length."""
        flat = " ".join(str(text).split())
        flat = McpCatalog.URL_USERINFO.sub(r"\g<scheme>", flat)
        flat = McpCatalog.BEARER_TOKEN.sub("Bearer ***", flat)
        flat = McpCatalog.KEYED_SECRET.sub(r"\1=***", flat)
        if len(flat) > MAX_FAILURE_CHARS:
            flat = flat[: MAX_FAILURE_CHARS - 3].rstrip() + "..."
        return flat

    @staticmethod
    def summarize(error: BaseException) -> str:
        """The bounded, scrubbed one-liner stored for a failed server."""
        message = str(error).strip()
        return McpCatalog.scrub(message or type(error).__name__)

    @classmethod
    async def of(
        cls,
        servers: Iterable[McpServerSpec],
        port: McpDiscoveryPort,
    ) -> McpCatalog:
        """Discover every enabled server, degrading per server.

        One server's exception becomes its failure summary and the remaining
        servers are still queried. A duplicate server name is a declaration
        error, not a degradation.
        """
        if not isinstance(port, McpDiscoveryPort):
            raise ValidationError("mcp catalogue needs an McpDiscoveryPort")
        tools: list[McpToolDeclaration] = []
        failures: dict[str, str] = {}
        seen_servers: set[str] = set()
        seen_tools: set[tuple[str, str]] = set()
        for server in servers:
            if not isinstance(server, McpServerSpec):
                raise ValidationError(f"mcp catalogue servers must be specs, got {server!r}")
            if server.name in seen_servers:
                raise ValidationError(f"duplicate MCP server {server.name!r}")
            seen_servers.add(server.name)
            if not server.enabled:
                continue
            try:
                declarations = tuple(await port.list_tools(server))
            except Exception as exc:  # failure is data, not control flow
                failures[server.name] = cls.summarize(exc)
                continue
            for declaration in declarations:
                if not isinstance(declaration, McpToolDeclaration):
                    failures.setdefault(
                        server.name,
                        cls.scrub(f"port returned {type(declaration).__name__}, not a declaration"),
                    )
                    continue
                if declaration.server != server.name:
                    failures.setdefault(
                        server.name,
                        cls.scrub(f"port returned a tool of server {declaration.server!r}"),
                    )
                    continue
                if server.allowed_tools and declaration.name not in server.allowed_tools:
                    continue
                key = (declaration.server, declaration.name)
                if key in seen_tools:
                    continue
                seen_tools.add(key)
                tools.append(declaration)
        return cls(tools=tuple(tools), failures=failures)

    def failure(self, server: str) -> str | None:
        """The summary of one failed server, or ``None`` if it answered."""
        return self.failures.get(server)

    def to_tool_specs(self) -> tuple[ToolSpec, ...]:
        """Project the declarations to assist tool specs, names flattened.

        Flattening resolves collisions in declaration order, so the same
        catalogue always yields the same names. A declaration without a
        description still gets one, because a tool spec requires it.
        """
        specs: list[ToolSpec] = []
        taken: set[str] = set()
        for declaration in self.tools:
            name = McpToolName.of(
                declaration.server,
                declaration.name,
                existing=frozenset(taken),
            )
            taken.add(name.value)
            description = (
                declaration.description or f"MCP tool {declaration.name} on {declaration.server}"
            )
            specs.append(
                ToolSpec(
                    name=name.value,
                    description=description,
                    schema=declaration.input_schema,
                    required_scope=declaration.required_scope,
                )
            )
        return tuple(specs)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "tools": [tool.to_json() for tool in self.tools],
            "failures": {server: self.failures[server] for server in sorted(self.failures)},
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> McpCatalog:
        where = "mcp catalogue"
        payload = JsonShape.fields(data, {"schema_version", "tools", "failures"}, where=where)
        JsonShape.version(payload, where=where)
        raw_failures = JsonShape.object(payload.get("failures"), where=f"{where}.failures")
        failures: dict[str, str] = {}
        for server, summary in raw_failures.items():
            if not isinstance(summary, str):
                raise TypeError(f"{where}.failures.{server} must be a string")
            failures[server] = summary
        return cls(
            tools=tuple(
                McpToolDeclaration.from_json(item)
                for item in JsonShape.items(payload, "tools", where=where)
            ),
            failures=failures,
        )
