# tests/unit/test_assist_tool_ports.py
"""The optional ports, the confined file access and the built-in registry."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from rhosocial.agentplane.assist.tools import (
    AsyncSearchPort,
    AsyncWeatherPort,
    BuiltinTools,
    FileAccessPort,
    FileContent,
    FileListing,
    FindFilesRequest,
    LocalFileAccess,
    ReadFileRequest,
    SearchHit,
    SearchRequest,
    SearchResult,
    ShellOutput,
    ShellPort,
    ShellRequest,
    ToolSpec,
    WeatherDay,
    WeatherForecast,
    WeatherRequest,
)
from rhosocial.agentplane.errors import NotFound, PermissionDenied, ValidationError


class _AllowAll:
    """An authoriser that delegates every decision to the required scope."""

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool:
        return True


class _FakeSearch(AsyncSearchPort):
    async def search(self, request: SearchRequest) -> SearchResult:
        return SearchResult(
            query=request.query,
            hits=(SearchHit(title="Example", url="https://example.test", snippet="hi"),),
        )


class _FakeWeather(AsyncWeatherPort):
    async def forecast(self, request: WeatherRequest) -> WeatherForecast:
        return WeatherForecast(
            location=request.location,
            days=(
                WeatherDay(
                    date="2024-01-01",
                    condition="clear",
                    high_celsius=20.0,
                    low_celsius=10.0,
                ),
            ),
            source="fake",
        )


class _FakeShell(ShellPort):
    def run(self, request: ShellRequest) -> ShellOutput:
        return ShellOutput(argv=request.argv, exit_code=0, stdout="ok")


class _FakeFiles(FileAccessPort):
    @property
    def root(self) -> Path:
        return Path(".")

    def find(self, request: FindFilesRequest) -> FileListing:
        return FileListing(pattern=request.pattern)

    def read(self, request: ReadFileRequest) -> FileContent:
        return FileContent(path=request.path, text="", size=0)


@pytest.fixture()
def access(tmp_path: Path) -> LocalFileAccess:
    root = tmp_path / "root"
    root.mkdir()
    (root / "notes.txt").write_text("hello", encoding="utf-8")
    (root / "big.txt").write_text("x" * 100, encoding="utf-8")
    (root / "sub").mkdir()
    (root / "sub" / "deep.txt").write_text("deep", encoding="utf-8")
    return LocalFileAccess(root=root, max_bytes=32, max_entries=10)


def test_read_returns_bounded_text(access: LocalFileAccess) -> None:
    content = access.read(ReadFileRequest(path="notes.txt"))
    assert content.text == "hello"
    assert content.path == "notes.txt"
    assert content.size == 5
    assert not content.truncated


def test_read_truncates_at_the_limit(access: LocalFileAccess) -> None:
    content = access.read(ReadFileRequest(path="big.txt"))
    assert len(content.text) == 32
    assert content.truncated
    assert content.size == 100


def test_read_refuses_traversal_and_absolute_paths(access: LocalFileAccess, tmp_path: Path) -> None:
    with pytest.raises(PermissionDenied):
        access.read(ReadFileRequest(path="../outside.txt"))
    with pytest.raises(PermissionDenied):
        access.read(ReadFileRequest(path=str(access.root / "notes.txt")))


def test_read_missing_file_is_not_found(access: LocalFileAccess) -> None:
    with pytest.raises(NotFound):
        access.read(ReadFileRequest(path="missing.txt"))


def test_read_refuses_a_directory(access: LocalFileAccess) -> None:
    with pytest.raises(ValidationError):
        access.read(ReadFileRequest(path="sub"))


def test_symlink_escape_is_refused(access: LocalFileAccess, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("secret", encoding="utf-8")
    link = access.root / "escape"
    try:
        os.symlink(outside, link)
    except OSError:
        pytest.skip("symlinks are not permitted on this platform")
    with pytest.raises(PermissionDenied):
        access.read(ReadFileRequest(path="escape/secret.txt"))


def test_find_is_bounded_and_rooted(access: LocalFileAccess) -> None:
    listing = access.find(FindFilesRequest(pattern="**/*.txt", limit=2))
    assert listing.truncated
    assert len(listing.entries) == 2
    assert all(not entry.directory for entry in listing.entries)
    assert all(not entry.path.startswith("..") for entry in listing.entries)


def test_find_rejects_escaping_patterns() -> None:
    with pytest.raises(ValidationError):
        FindFilesRequest(pattern="../*")
    with pytest.raises(ValidationError):
        FindFilesRequest(pattern="C:/secret/*")
    with pytest.raises(ValidationError):
        FindFilesRequest(pattern="/secret/*")


def test_root_must_be_a_directory(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        LocalFileAccess(root=tmp_path / "missing")


def test_ports_declare_scoped_tool_specs() -> None:
    assert AsyncSearchPort.SPEC.name == "search"
    assert AsyncSearchPort.SPEC.required_scope == "assist.search:read"
    assert AsyncWeatherPort.SPEC.name == "weather"
    assert AsyncWeatherPort.SPEC.required_scope == "assist.weather:read"
    assert FileAccessPort.SPEC.name == "files"
    assert FileAccessPort.SPEC.required_scope == "assist.files:read"
    assert ShellPort.SPEC.name == "shell"
    assert ShellPort.SPEC.required_scope == "assist.shell:execute"


async def test_port_fakes_are_awaitable() -> None:
    search = await _FakeSearch().search(SearchRequest(query="agentplane"))
    assert search.hits[0].title == "Example"
    forecast = await _FakeWeather().forecast(WeatherRequest(location="Shanghai"))
    assert forecast.location == "Shanghai"


def test_requests_are_bounded() -> None:
    with pytest.raises(ValidationError):
        SearchRequest(query="")
    with pytest.raises(ValidationError):
        SearchRequest(query="x", limit=99)
    with pytest.raises(ValidationError):
        WeatherRequest(location="x", days=30)
    with pytest.raises(ValidationError):
        ShellRequest(argv=())


def test_default_registry_has_only_calculator_and_calendar() -> None:
    registry = BuiltinTools.builtin_registry(_AllowAll())
    assert set(registry.specs) == {"calculator", "calendar"}


def test_registry_registers_only_provided_ports() -> None:
    registry = BuiltinTools.builtin_registry(_AllowAll(), search=_FakeSearch())
    assert set(registry.specs) == {"calculator", "calendar", "search"}
    assert "weather" not in registry.specs
    with_files = BuiltinTools.builtin_registry(
        _AllowAll(), files=_FakeFiles(), weather=_FakeWeather()
    )
    assert set(with_files.specs) == {"calculator", "calendar", "files", "weather"}


def test_shell_registers_only_when_the_deployment_provides_it() -> None:
    assert "shell" not in BuiltinTools.builtin_registry(_AllowAll()).specs
    provided = BuiltinTools.builtin_registry(_AllowAll(), shell=_FakeShell())
    assert "shell" in provided.specs


def test_registry_enforces_port_scopes() -> None:
    registry = BuiltinTools.builtin_registry(_AllowAll(), search=_FakeSearch())
    assert not registry.permits("search", subject="alice", scopes=frozenset())
    assert registry.permits("search", subject="alice", scopes=frozenset({"assist.search:read"}))
