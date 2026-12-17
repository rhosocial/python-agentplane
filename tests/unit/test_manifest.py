# tests/unit/test_manifest.py

"""The manifest contract of ``docs/domain-app-spec.md``, read as a consumer.

The console trusts an application only after these value objects have validated
what it publishes. The tests pin the tolerant version reading, the rejections
that mark an application ``invalid``, and the two compatibility promises:
unknown fields are ignored, and ``embed`` is a valid declaration the dashboard
does not render yet.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from rhosocial.agentplane.registry import (
    SCHEMA_VERSION,
    AppManifest,
    AppVersion,
    ManifestError,
    ManifestVersionError,
    WidgetDescriptor,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"


def published_manifest() -> dict[str, Any]:
    """The example from the specification, as an application publishes it."""
    return json.loads((FIXTURES / "agent-app.json").read_text(encoding="utf-8"))


def manifest_document(**overrides: Any) -> dict[str, Any]:
    """The published example with *overrides* applied at the top level."""
    document = published_manifest()
    document.update(overrides)
    return document


# --- versions -------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("1.2.3", "1.2.3"),
        ("v1.2.3", "1.2.3"),
        ("1.0.0.dev1", "1.0.0-dev1"),
        ("1.0.0a1", "1.0.0-a1"),
        ("1.0.0b2", "1.0.0-b2"),
        ("1.0.0rc1", "1.0.0-rc1"),
        ("1.0.0.post1", "1.0.0+post1"),
        ("1.2.3+build.7", "1.2.3+build.7"),
    ],
)
def test_version_is_normalised(raw: str, expected: str) -> None:
    assert str(AppVersion.parse(raw)) == expected


def test_version_keeps_the_marker_in_the_right_slot() -> None:
    prerelease = AppVersion.parse("1.0.0.dev1")
    assert (prerelease.major, prerelease.minor, prerelease.patch) == (1, 0, 0)
    assert prerelease.prerelease == ("dev1",)
    assert prerelease.build == ""

    post = AppVersion.parse("1.0.0.post1")
    assert post.prerelease == ()
    assert post.build == "post1"


@pytest.mark.parametrize(
    "raw",
    ["1.2.3", "v1.2.3", "1.0.0.dev1", "1.0.0.post1", "1.2.3+build.7"],
)
def test_version_reading_is_idempotent(raw: str) -> None:
    once = AppVersion.parse(raw)
    assert AppVersion.parse(str(once)) == once


@pytest.mark.parametrize("raw", ["1.0.0a1", "1.0.0b2", "1.0.0rc1", "1.2.3-rc1"])
def test_a_normalised_prerelease_can_be_read_again(raw: str) -> None:
    once = AppVersion.parse(raw)
    assert AppVersion.parse(str(once)) == once


@pytest.mark.parametrize("raw", ["1.2", "1.2.3.4", "", "not-a-version", "   ", None])
def test_an_unreadable_version_is_rejected(raw: object) -> None:
    with pytest.raises(ManifestVersionError):
        AppVersion.parse(raw)


def test_a_prerelease_sorts_before_its_release() -> None:
    assert AppVersion.parse("1.0.0-a1") < AppVersion.parse("1.0.0")


def test_numeric_prerelease_identifiers_compare_numerically() -> None:
    assert AppVersion.parse("1.0.0-9") < AppVersion.parse("1.0.0-10")
    # Alphanumeric identifiers compare lexically, as semver requires.
    assert AppVersion.parse("1.0.0-a10") < AppVersion.parse("1.0.0-a9")


def test_a_language_tag_may_use_the_catalogue_underscore() -> None:
    document = manifest_document(languages=["en", "zh_CN"], default_language="zh_CN")

    manifest = AppManifest.from_mapping(document)

    # BCP 47 spells it with a hyphen; the catalogue spelling is normalised.
    assert manifest.languages == ("en", "zh-CN")
    assert manifest.default_language == "zh-CN"


def test_a_later_release_sorts_after() -> None:
    assert AppVersion.parse("1.0.0") < AppVersion.parse("1.0.1")
    assert AppVersion.parse("1.0.1") < AppVersion.parse("1.1.0")
    assert AppVersion.parse("1.1.0") < AppVersion.parse("2.0.0")


def test_build_metadata_is_outside_ordering() -> None:
    low = AppVersion.parse("1.2.3+build.7")
    high = AppVersion.parse("1.2.3+build.9")

    assert not low < high
    assert not high < low
    assert low == high
    assert AppVersion.parse("1.2.3") < AppVersion.parse("1.2.4+build.7")


# --- the published example ------------------------------------------------


def test_the_published_example_parses() -> None:
    manifest = AppManifest.from_mapping(published_manifest())

    assert manifest.schema_version == SCHEMA_VERSION
    assert manifest.app_id == "ghat"
    assert manifest.name == "GitHub Actions Tracker"
    assert manifest.version == AppVersion.parse("1.0.0.dev1")
    assert manifest.languages == ("en", "zh-CN")
    assert manifest.default_language == "en"
    assert manifest.owner.name == "Rho Social"
    assert manifest.entry_points["mcp"] == "https://ghat.example.com/mcp"
    assert manifest.health["ready"] == "https://ghat.example.com/readyz"
    assert manifest.identity["binding"] == "token_claims"
    assert [item.name for item in manifest.permissions] == ["ghat.runs:read"]
    assert manifest.permissions[0].label["zh-CN"] == "读取运行"


def test_widget_declarations_are_read_with_their_defaults() -> None:
    summary, link = AppManifest.from_mapping(published_manifest()).widgets

    assert summary.kind == "summary"
    assert summary.size == "wide"
    assert summary.refresh_seconds == 60
    assert summary.required_permission == "ghat.runs:read"

    assert link.kind == "link"
    assert link.size == "normal"
    assert link.refresh_seconds is None
    assert link.required_permission is None


def test_the_example_round_trips() -> None:
    manifest = AppManifest.from_mapping(published_manifest())

    assert AppManifest.from_mapping(manifest.to_mapping()) == manifest


def test_version_is_a_string_in_the_output() -> None:
    document = AppManifest.from_mapping(published_manifest()).to_mapping()

    assert isinstance(document["version"], str)
    assert document["version"] == "1.0.0-dev1"


def test_the_output_can_be_published_as_json() -> None:
    document = AppManifest.from_mapping(published_manifest()).to_mapping()

    assert json.loads(json.dumps(document))["app_id"] == "ghat"


# --- rejections -----------------------------------------------------------


@pytest.mark.parametrize("app_id", ["Ghat", "1ghat", "gh at", "ghat/", "-ghat", ""])
def test_app_id_must_be_a_permission_namespace(app_id: str) -> None:
    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(app_id=app_id))


@pytest.mark.parametrize("name", ["other.runs:read", "runs:read", "ghat", ""])
def test_permission_must_live_in_the_app_namespace(name: str) -> None:
    document = manifest_document(permissions=[{"name": name, "label": {"en": name}}])

    with pytest.raises(ManifestError):
        AppManifest.from_mapping(document)


def test_default_language_must_be_declared() -> None:
    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(default_language="ja"))


@pytest.mark.parametrize(
    "web",
    ["ftp://ghat.example.com/", "ghat.example.com/", "javascript:alert(1)", "/"],
)
def test_entry_point_must_be_http(web: str) -> None:
    document = manifest_document(entry_points={"web": web})

    with pytest.raises(ManifestError):
        AppManifest.from_mapping(document)


def test_health_url_must_be_http() -> None:
    document = manifest_document(health={"live": "/livez"})

    with pytest.raises(ManifestError):
        AppManifest.from_mapping(document)


@pytest.mark.parametrize("kind", ["iframe", "html"])
def test_an_unknown_widget_kind_is_kept_but_not_rendered(kind: str) -> None:
    widget = {"id": "custom", "kind": kind, "url": "https://ghat.example.com/custom"}

    manifest = AppManifest.from_mapping(manifest_document(widgets=[widget]))

    # A newer platform may declare a kind this console does not know; the
    # document stays valid and the dashboard simply skips the card.
    assert manifest.widgets[0].supported is False
    assert manifest.supported_widgets == ()


def test_a_widget_needs_a_kind() -> None:
    widget = {"id": "custom", "kind": "", "url": "https://ghat.example.com/custom"}

    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(widgets=[widget]))


def test_a_feed_needs_a_url() -> None:
    document = manifest_document(feeds=[{"id": "digest", "title": {"en": "Digest"}}])

    with pytest.raises(ManifestError):
        AppManifest.from_mapping(document)


def test_a_feed_with_a_url_is_accepted() -> None:
    document = manifest_document(
        feeds=[{"id": "digest", "url": "https://ghat.example.com/feeds/digest"}]
    )
    (feed,) = AppManifest.from_mapping(document).feeds

    assert feed.id == "digest"
    assert feed.url == "https://ghat.example.com/feeds/digest"
    assert feed.required_permission is None


@pytest.mark.parametrize("schema_version", ["one", "2", 1.5, None, [1]])
def test_schema_version_must_be_an_integer(schema_version: object) -> None:
    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(schema_version=schema_version))


@pytest.mark.parametrize("schema_version", [0, -1])
def test_schema_version_must_be_positive(schema_version: int) -> None:
    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(schema_version=schema_version))


def test_manifest_with_an_unreadable_version_is_refused() -> None:
    # The reader's error is wrapped, so a caller that catches ``ManifestError``
    # sees every reason a document was refused.
    with pytest.raises(ManifestError):
        AppManifest.from_mapping(manifest_document(version="not-a-version"))


# --- compatibility --------------------------------------------------------


def test_embed_is_declared_but_not_rendered() -> None:
    document = manifest_document(
        widgets=[
            {
                "id": "sandbox",
                "kind": "embed",
                "title": {"en": "Embedded view"},
                "url": "https://ghat.example.com/embed",
            },
            {
                "id": "open-console",
                "kind": "link",
                "title": {"en": "Open tracker"},
                "url": "https://ghat.example.com/",
            },
        ]
    )
    manifest = AppManifest.from_mapping(document)

    assert [widget.kind for widget in manifest.widgets] == ["embed", "link"]
    assert [widget.id for widget in manifest.supported_widgets] == ["open-console"]
    assert manifest.widgets[0].supported is False
    assert WidgetDescriptor.from_mapping(document["widgets"][0]).supported is False


def test_unknown_top_level_fields_are_ignored() -> None:
    document = manifest_document(
        future_section={"anything": ["at", "all"]},
        experimental_flag=True,
    )

    manifest = AppManifest.from_mapping(document)
    published = manifest.to_mapping()

    assert manifest == AppManifest.from_mapping(published_manifest())
    assert "future_section" not in published
    assert "experimental_flag" not in published
