# src/rhosocial/agentplane/assist/tools/ports.py

"""Optional tool ports: contracts only, never a default implementation.

The framework declares what a search, weather, file-access or shell tool looks
like and which scope it needs; the application supplies the implementation.
The shell only renders the typed results. A port with no implementation in
the registry cannot be called at all.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Protocol

from ...errors import ValidationError
from .contracts import ToolSpec


@dataclass(frozen=True)
class SearchRequest:
    """One bounded web search."""

    query: str
    limit: int = 5

    MAX_QUERY_CHARS: ClassVar[int] = 200
    MAX_LIMIT: ClassVar[int] = 10

    def __post_init__(self) -> None:
        if not self.query.strip():
            raise ValidationError("search query must not be empty")
        if len(self.query) > self.MAX_QUERY_CHARS:
            raise ValidationError(f"search query exceeds {self.MAX_QUERY_CHARS} characters")
        if not 1 <= self.limit <= self.MAX_LIMIT:
            raise ValidationError(f"search limit must be within 1..{self.MAX_LIMIT}")


@dataclass(frozen=True)
class SearchHit:
    """One search result; the snippet is bounded by the provider."""

    title: str
    url: str
    snippet: str = ""


@dataclass(frozen=True)
class SearchResult:
    """The typed answer of a search port."""

    query: str
    hits: tuple[SearchHit, ...] = ()
    truncated: bool = False


@dataclass(frozen=True)
class WeatherRequest:
    """One forecast request for a named place."""

    location: str
    days: int = 1

    MAX_LOCATION_CHARS: ClassVar[int] = 120
    MAX_DAYS: ClassVar[int] = 7

    def __post_init__(self) -> None:
        if not self.location.strip():
            raise ValidationError("weather location must not be empty")
        if len(self.location) > self.MAX_LOCATION_CHARS:
            raise ValidationError(f"weather location exceeds {self.MAX_LOCATION_CHARS} characters")
        if not 1 <= self.days <= self.MAX_DAYS:
            raise ValidationError(f"weather days must be within 1..{self.MAX_DAYS}")


@dataclass(frozen=True)
class WeatherDay:
    """One day of a forecast; temperatures are degrees Celsius."""

    date: str
    condition: str
    high_celsius: float
    low_celsius: float


@dataclass(frozen=True)
class WeatherForecast:
    """The typed answer of a weather port."""

    location: str
    days: tuple[WeatherDay, ...] = ()
    source: str = ""


@dataclass(frozen=True)
class FindFilesRequest:
    """A bounded search for entries under the port's root."""

    pattern: str = "*"
    limit: int = 20
    directories: bool = False

    MAX_PATTERN_CHARS: ClassVar[int] = 120
    MAX_LIMIT: ClassVar[int] = 100

    def __post_init__(self) -> None:
        if not self.pattern:
            raise ValidationError("file pattern must not be empty")
        if len(self.pattern) > self.MAX_PATTERN_CHARS:
            raise ValidationError(f"file pattern exceeds {self.MAX_PATTERN_CHARS} characters")
        candidate = Path(self.pattern)
        # ``is_absolute`` and ``drive`` are platform answers: a Windows path on a
        # POSIX host carries neither, so the spelling is checked too. A pattern
        # is relative to the port's root on every platform.
        if (
            candidate.is_absolute()
            or candidate.drive
            or self.pattern.startswith(("/", "\\"))
            or (len(self.pattern) > 1 and self.pattern[1] == ":")
        ):
            raise ValidationError("file pattern must be relative to the root")
        if ".." in candidate.parts:
            raise ValidationError("file pattern must not traverse upwards")
        if not 1 <= self.limit <= self.MAX_LIMIT:
            raise ValidationError(f"file limit must be within 1..{self.MAX_LIMIT}")


@dataclass(frozen=True)
class FileEntry:
    """One entry found under the root, named relative to it."""

    path: str
    size: int
    directory: bool = False


@dataclass(frozen=True)
class FileListing:
    """The bounded answer of a find request."""

    pattern: str
    entries: tuple[FileEntry, ...] = ()
    truncated: bool = False


@dataclass(frozen=True)
class ReadFileRequest:
    """A request for one text file under the root."""

    path: str
    max_bytes: int | None = None

    MAX_PATH_CHARS: ClassVar[int] = 400

    def __post_init__(self) -> None:
        if not self.path:
            raise ValidationError("file path must not be empty")
        if len(self.path) > self.MAX_PATH_CHARS:
            raise ValidationError(f"file path exceeds {self.MAX_PATH_CHARS} characters")
        if self.max_bytes is not None and self.max_bytes <= 0:
            raise ValidationError("max_bytes must be positive when given")


@dataclass(frozen=True)
class FileContent:
    """The bounded text of one file; ``truncated`` says the read was capped."""

    path: str
    text: str
    size: int
    truncated: bool = False


@dataclass(frozen=True)
class ShellRequest:
    """One command to run, as an argument vector (never a shell string)."""

    argv: tuple[str, ...]
    timeout_seconds: float = 30.0
    max_output_chars: int = 8000

    MAX_ARGV: ClassVar[int] = 32
    MAX_TIMEOUT_SECONDS: ClassVar[float] = 300.0

    def __post_init__(self) -> None:
        if not self.argv:
            raise ValidationError("shell command needs a non-empty argv")
        if len(self.argv) > self.MAX_ARGV:
            raise ValidationError(f"shell command exceeds {self.MAX_ARGV} arguments")
        if any(not isinstance(part, str) or not part for part in self.argv):
            raise ValidationError("every argv element must be a non-empty string")
        if not 0 < self.timeout_seconds <= self.MAX_TIMEOUT_SECONDS:
            raise ValidationError(f"timeout must be within 0..{self.MAX_TIMEOUT_SECONDS} seconds")
        if self.max_output_chars <= 0:
            raise ValidationError("max output chars must be positive")


@dataclass(frozen=True)
class ShellOutput:
    """The typed answer of a shell port, bounded by the request."""

    argv: tuple[str, ...]
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    truncated: bool = False
    timed_out: bool = False


class AsyncSearchPort(Protocol):
    """A web-search implementation supplied by the application.

    Required scope: ``assist.search:read``. The frontend only displays the
    :class:`SearchResult`; there is no built-in backend and no network access
    in this package.
    """

    SPEC: ClassVar[ToolSpec] = ToolSpec(
        name="search",
        description="Search the web and return bounded, typed hits.",
        schema={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "limit": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": SearchRequest.MAX_LIMIT,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
        required_scope="assist.search:read",
    )

    async def search(self, request: SearchRequest) -> SearchResult: ...


class AsyncWeatherPort(Protocol):
    """A weather provider supplied by the application.

    Required scope: ``assist.weather:read``. The frontend only displays the
    :class:`WeatherForecast`; there is no built-in provider.
    """

    SPEC: ClassVar[ToolSpec] = ToolSpec(
        name="weather",
        description="Look up a bounded forecast for a place.",
        schema={
            "type": "object",
            "properties": {
                "location": {"type": "string"},
                "days": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": WeatherRequest.MAX_DAYS,
                },
            },
            "required": ["location"],
            "additionalProperties": False,
        },
        required_scope="assist.weather:read",
    )

    async def forecast(self, request: WeatherRequest) -> WeatherForecast: ...


class FileAccessPort(Protocol):
    """A root-confined, read-only file implementation supplied by the application.

    Required scope: ``assist.files:read``. Implementations must resolve every
    requested path against :attr:`root` and refuse anything that leaves it; see
    :class:`rhosocial.agentplane.assist.tools.files.LocalFileAccess`.
    """

    SPEC: ClassVar[ToolSpec] = ToolSpec(
        name="files",
        description="Find and read files under a configured root, read-only.",
        schema={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "pattern": {"type": "string"},
                "max_bytes": {"type": "integer", "minimum": 1},
            },
            "additionalProperties": False,
        },
        required_scope="assist.files:read",
    )

    @property
    def root(self) -> Path: ...

    def find(self, request: FindFilesRequest) -> FileListing: ...

    def read(self, request: ReadFileRequest) -> FileContent: ...


class ShellPort(Protocol):
    """A whitelisted command runner supplied by the deployment.

    Required scope: ``assist.shell:execute``. The framework ships no
    implementation, ever: a deployment that wants a shell tool must implement
    this port with its own allowlist and register it explicitly. The shell
    only displays the :class:`ShellOutput`.
    """

    SPEC: ClassVar[ToolSpec] = ToolSpec(
        name="shell",
        description="Run one whitelisted command and return its typed output.",
        schema={
            "type": "object",
            "properties": {
                "argv": {"type": "array", "items": {"type": "string"}},
                "timeout_seconds": {"type": "number", "minimum": 0.1},
            },
            "required": ["argv"],
            "additionalProperties": False,
        },
        required_scope="assist.shell:execute",
    )

    def run(self, request: ShellRequest) -> ShellOutput: ...
