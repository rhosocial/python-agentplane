# src/rhosocial/agentplane/assist/tools/files.py

"""A root-confined, read-only file access implementation.

Every request path is resolved and checked against the root before any I/O:
path traversal, absolute paths and symlinks that leave the root are refused.
The class has no write, move or delete method by design. The check is
best-effort against a workspace that changes under our feet; it is not a
sandbox against a hostile local process.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar

from ...errors import NotFound, PermissionDenied, ValidationError
from .contracts import ToolSpec
from .ports import (
    FileAccessPort,
    FileContent,
    FileEntry,
    FileListing,
    FindFilesRequest,
    ReadFileRequest,
)


@dataclass(frozen=True)
class LocalFileAccess:
    """Read-only file access bounded to one resolved root directory."""

    root: Path
    max_bytes: int = 64 * 1024
    max_entries: int = 100

    SPEC: ClassVar[ToolSpec] = FileAccessPort.SPEC

    def __post_init__(self) -> None:
        if self.max_bytes <= 0:
            raise ValidationError("max_bytes must be positive")
        if self.max_entries <= 0:
            raise ValidationError("max_entries must be positive")
        resolved = Path(self.root).resolve()
        if not resolved.is_dir():
            raise ValidationError(f"file root is not a directory: {self.root}")
        object.__setattr__(self, "root", resolved)

    def relative(self, path: Path) -> str:
        """The path as the frontend sees it: relative to the root, POSIX style."""
        return path.relative_to(self.root).as_posix()

    def resolve_path(self, requested: str) -> Path:
        """Resolve one requested path inside the root, or refuse it."""
        if not isinstance(requested, str) or not requested:
            raise ValidationError("file path must be a non-empty string")
        if "\x00" in requested:
            raise ValidationError("file path must not contain NUL")
        if len(requested) > ReadFileRequest.MAX_PATH_CHARS:
            raise ValidationError(f"file path exceeds {ReadFileRequest.MAX_PATH_CHARS} characters")
        candidate = Path(requested)
        if candidate.is_absolute() or candidate.drive:
            raise PermissionDenied(f"absolute paths are outside the root: {requested!r}")
        if ".." in candidate.parts:
            raise PermissionDenied(f"path traversal is refused: {requested!r}")
        resolved = (self.root / candidate).resolve()
        if not resolved.is_relative_to(self.root):
            raise PermissionDenied(f"path escapes the root: {requested!r}")
        return resolved

    def find(self, request: FindFilesRequest) -> FileListing:
        """List matching entries under the root, bounded and escape-filtered."""
        try:
            matches = sorted(self.root.glob(request.pattern))
        except (ValueError, OSError) as exc:
            raise ValidationError(f"invalid file pattern: {request.pattern!r}") from exc
        limit = min(request.limit, self.max_entries)
        entries: list[FileEntry] = []
        truncated = False
        for match in matches:
            try:
                resolved = match.resolve()
            except OSError:
                continue
            if not resolved.is_relative_to(self.root):
                continue
            try:
                stat = resolved.stat()
            except OSError:
                continue
            directory = resolved.is_dir()
            if directory and not request.directories:
                continue
            if len(entries) >= limit:
                truncated = True
                break
            entries.append(
                FileEntry(path=self.relative(resolved), size=stat.st_size, directory=directory)
            )
        return FileListing(pattern=request.pattern, entries=tuple(entries), truncated=truncated)

    def read(self, request: ReadFileRequest) -> FileContent:
        """Read one UTF-8 text file, capped at the access's byte limit."""
        resolved = self.resolve_path(request.path)
        if not resolved.exists():
            raise NotFound(f"file not found: {request.path}")
        if not resolved.is_file():
            raise ValidationError(f"not a regular file: {request.path}")
        limit = self.max_bytes if request.max_bytes is None else request.max_bytes
        limit = min(limit, self.max_bytes)
        size = resolved.stat().st_size
        with resolved.open("rb") as handle:
            data = handle.read(limit + 1)
        truncated = len(data) > limit
        if truncated:
            data = data[:limit]
        try:
            text = data.decode("utf-8", errors="ignore" if truncated else "strict")
        except UnicodeDecodeError as exc:
            raise ValidationError(f"file is not UTF-8 text: {request.path}") from exc
        return FileContent(path=self.relative(resolved), text=text, size=size, truncated=truncated)
