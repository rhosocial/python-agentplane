# src/rhosocial/agentplane/registry/manifest.py

"""What a domain application publishes about itself.

The management plane reads this document from ``/.well-known/agent-app.json``
and uses it for three things: what the application is, which permissions it can
grant, and which cards it offers the dashboard. Nothing here is a secret, and
nothing here is domain data -- see ``docs/domain-app-spec.md``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .version import AppVersion, ManifestVersionError

#: The manifest fields this platform understands. Unknown fields are ignored,
#: so an application may publish extra data without breaking an older console.
SCHEMA_VERSION = 1

_APP_ID = re.compile(r"^[a-z][a-z0-9_-]*$")
_LANGUAGE = re.compile(r"^[a-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
_URL = re.compile(r"^https?://\S+$")
#: Widget kinds the dashboard can render today. ``embed`` is reserved: a valid
#: declaration, but the console skips it until the sandbox contract lands. Any
#: other kind is kept in the manifest and skipped the same way.
SUPPORTED_WIDGET_KINDS = frozenset({"summary", "link"})


class ManifestError(ValueError):
    """The document cannot be trusted as an application manifest."""


@dataclass(frozen=True)
class OwnerDescriptor:
    """Who runs the application, for the operator reading the catalogue."""

    name: str = ""
    contact: str = ""

    @classmethod
    def from_mapping(cls, raw: object) -> OwnerDescriptor:
        data = raw if isinstance(raw, Mapping) else {}
        return cls(name=str(data.get("name") or ""), contact=str(data.get("contact") or ""))

    def to_mapping(self) -> dict[str, str]:
        return {"name": self.name, "contact": self.contact}


@dataclass(frozen=True)
class PermissionDescriptor:
    """One permission the application can judge, with its translated label."""

    name: str
    label: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def from_mapping(cls, raw: object, app_id: str) -> PermissionDescriptor:
        if not isinstance(raw, Mapping):
            raise ManifestError("a permission must be an object")
        name = str(raw.get("name") or "")
        if not name.startswith(f"{app_id}."):
            raise ManifestError(f"permission {name!r} is outside the app id {app_id!r}")
        label = raw.get("label") or {}
        if not isinstance(label, Mapping):
            raise ManifestError(f"permission {name!r} has a label that is not an object")
        return cls(name=name, label={str(k): str(v) for k, v in label.items()})

    def to_mapping(self) -> dict[str, Any]:
        return {"name": self.name, "label": dict(self.label)}


@dataclass(frozen=True)
class WidgetDescriptor:
    """One card the application offers the dashboard.

    The application owns the content; the console owns the layout. A ``summary``
    returns data, a ``link`` navigates, and ``embed`` is reserved for the
    sandboxed iframe contract.
    """

    id: str
    kind: str
    title: Mapping[str, str] = field(default_factory=dict)
    url: str = ""
    required_permission: str | None = None
    size: str = "normal"
    refresh_seconds: int | None = None

    @property
    def supported(self) -> bool:
        """Whether the dashboard can render this kind today."""
        return self.kind in SUPPORTED_WIDGET_KINDS

    @classmethod
    def from_mapping(cls, raw: object) -> WidgetDescriptor:
        if not isinstance(raw, Mapping):
            raise ManifestError("a widget must be an object")
        widget_id = str(raw.get("id") or "")
        if not widget_id:
            raise ManifestError("a widget needs an id")
        kind = str(raw.get("kind") or "")
        if not kind:
            raise ManifestError(f"widget {widget_id!r} needs a kind")
        # An unknown kind is a newer platform's widget: keep it for the record,
        # and let the dashboard skip what it cannot render (see the spec).
        url = str(raw.get("url") or "")
        if kind != "summary" and not _URL.match(url):
            raise ManifestError(f"widget {widget_id!r} needs an http(s) url")
        title = raw.get("title") or {}
        if not isinstance(title, Mapping):
            raise ManifestError(f"widget {widget_id!r} has a title that is not an object")
        refresh = raw.get("refresh_seconds")
        return cls(
            id=widget_id,
            kind=kind,
            title={str(k): str(v) for k, v in title.items()},
            url=url,
            required_permission=(
                str(raw["required_permission"]) if raw.get("required_permission") else None
            ),
            size=str(raw.get("size") or "normal"),
            refresh_seconds=int(refresh) if refresh is not None else None,
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "title": dict(self.title),
            "url": self.url,
            "required_permission": self.required_permission,
            "size": self.size,
            "refresh_seconds": self.refresh_seconds,
        }


@dataclass(frozen=True)
class FeedDescriptor:
    """One recurring digest the application can hand the console."""

    id: str
    title: Mapping[str, str] = field(default_factory=dict)
    url: str = ""
    required_permission: str | None = None

    @classmethod
    def from_mapping(cls, raw: object) -> FeedDescriptor:
        if not isinstance(raw, Mapping):
            raise ManifestError("a feed must be an object")
        feed_id = str(raw.get("id") or "")
        if not feed_id:
            raise ManifestError("a feed needs an id")
        url = str(raw.get("url") or "")
        if not _URL.match(url):
            raise ManifestError(f"feed {feed_id!r} needs an http(s) url")
        title = raw.get("title") or {}
        if not isinstance(title, Mapping):
            raise ManifestError(f"feed {feed_id!r} has a title that is not an object")
        return cls(
            id=feed_id,
            title={str(k): str(v) for k, v in title.items()},
            url=url,
            required_permission=(
                str(raw["required_permission"]) if raw.get("required_permission") else None
            ),
        )

    def to_mapping(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "title": dict(self.title),
            "url": self.url,
            "required_permission": self.required_permission,
        }


@dataclass(frozen=True)
class AppManifest:
    """The document a domain application publishes for the management plane."""

    app_id: str
    name: str
    version: AppVersion
    languages: tuple[str, ...]
    default_language: str
    schema_version: int = SCHEMA_VERSION
    source: str = ""
    license: str = ""
    owner: OwnerDescriptor = field(default_factory=OwnerDescriptor)
    build: Mapping[str, str] = field(default_factory=dict)
    entry_points: Mapping[str, str] = field(default_factory=dict)
    health: Mapping[str, str] = field(default_factory=dict)
    identity: Mapping[str, Any] = field(default_factory=dict)
    permissions: tuple[PermissionDescriptor, ...] = ()
    widgets: tuple[WidgetDescriptor, ...] = ()
    feeds: tuple[FeedDescriptor, ...] = ()
    capabilities: Mapping[str, Any] = field(default_factory=dict)

    @property
    def supported_widgets(self) -> tuple[WidgetDescriptor, ...]:
        """The widgets the dashboard can render, in declaration order."""
        return tuple(widget for widget in self.widgets if widget.supported)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> AppManifest:
        """Read and validate a document; raise :class:`ManifestError` otherwise."""
        if not isinstance(raw, Mapping):
            raise ManifestError("a manifest must be an object")
        schema_version = raw.get("schema_version", SCHEMA_VERSION)
        if isinstance(schema_version, bool) or not isinstance(schema_version, int):
            raise ManifestError("schema_version must be an integer")
        if schema_version < 1:
            raise ManifestError("schema_version must be at least 1")

        app_id = str(raw.get("app_id") or "")
        if not _APP_ID.match(app_id):
            raise ManifestError(f"not an app id: {app_id!r}")
        name = str(raw.get("name") or "")
        if not name:
            raise ManifestError("a manifest needs a name")

        languages_raw = raw.get("languages") or ()
        if not isinstance(languages_raw, (list, tuple)) or not languages_raw:
            raise ManifestError("languages must be a non-empty list")
        # ``zh_CN`` is the catalogue spelling this project ships; BCP 47 spells
        # it ``zh-CN``, so the underscore is normalised rather than refused.
        languages = tuple(str(item).replace("_", "-") for item in languages_raw)
        for language in languages:
            if not _LANGUAGE.match(language):
                raise ManifestError(f"not a language tag: {language!r}")
        default_language = str(raw.get("default_language") or "").replace("_", "-")
        if default_language not in languages:
            raise ManifestError("default_language must be one of the declared languages")

        entry_points = cls._url_map(raw.get("entry_points"), "entry_points")
        health = cls._url_map(raw.get("health"), "health")

        try:
            version = AppVersion.parse(raw.get("version"))
        except ManifestVersionError as exc:
            raise ManifestError(str(exc)) from exc

        return cls(
            app_id=app_id,
            name=name,
            version=version,
            languages=languages,
            default_language=default_language,
            schema_version=schema_version,
            source=str(raw.get("source") or ""),
            license=str(raw.get("license") or ""),
            owner=OwnerDescriptor.from_mapping(raw.get("owner")),
            build={str(k): str(v) for k, v in (raw.get("build") or {}).items()},
            entry_points=entry_points,
            health=health,
            identity=dict(raw.get("identity") or {}),
            permissions=tuple(
                PermissionDescriptor.from_mapping(item, app_id)
                for item in (raw.get("permissions") or ())
            ),
            widgets=tuple(
                WidgetDescriptor.from_mapping(item) for item in (raw.get("widgets") or ())
            ),
            feeds=tuple(FeedDescriptor.from_mapping(item) for item in (raw.get("feeds") or ())),
            capabilities=dict(raw.get("capabilities") or {}),
        )

    @staticmethod
    def _url_map(raw: object, field_name: str) -> dict[str, str]:
        """A string map whose every value is an http(s) URL."""
        data = raw if isinstance(raw, Mapping) else {}
        resolved: dict[str, str] = {}
        for key, value in data.items():
            text = str(value)
            if not _URL.match(text):
                raise ManifestError(f"{field_name}.{key} is not an http(s) url")
            resolved[str(key)] = text
        return resolved

    def to_mapping(self) -> dict[str, Any]:
        """The document as JSON-serialisable data (``version`` is a string)."""
        return {
            "schema_version": self.schema_version,
            "app_id": self.app_id,
            "name": self.name,
            "version": str(self.version),
            "source": self.source,
            "license": self.license,
            "owner": self.owner.to_mapping(),
            "build": dict(self.build),
            "languages": list(self.languages),
            "default_language": self.default_language,
            "entry_points": dict(self.entry_points),
            "health": dict(self.health),
            "identity": dict(self.identity),
            "permissions": [item.to_mapping() for item in self.permissions],
            "widgets": [item.to_mapping() for item in self.widgets],
            "feeds": [item.to_mapping() for item in self.feeds],
            "capabilities": dict(self.capabilities),
        }
