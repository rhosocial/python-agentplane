# apps/console/tests/test_assistant_panel.py

"""The assistant panel: its catalog, the macro it renders through, its downgrade.

Every part is a typed value; nothing here decodes a payload or reads a schema.
The panel declares the kinds the console can honour, so a richer part from a
newer model still reaches the operator as words, and a plain part keeps the
panel's own rendering.
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.assistant import (  # noqa: E402
    ConsoleAssistantPanel,
    ConsolePanelPart,
    ConsoleUIParts,
)
from rhosocial.agentplane_console.fastapi import FastApiConsole  # noqa: E402
from rhosocial.agentplane_console.pages import TEMPLATES_DIR, ConsolePages  # noqa: E402
from rhosocial.agentplane_console.registry import AppCard  # noqa: E402
from rhosocial.agentplane_console.settings import ConsoleSettings  # noqa: E402
from rhosocial.webui import WebUIAssets  # noqa: E402

from rhosocial.agentplane.assist import (  # noqa: E402
    MessagePart,
    PartKind,
    TextPart,
    UIChoicePart,
    UIConfirmPart,
    UIDiffPart,
    UIErrorPart,
    UIField,
    UIFormPart,
    UIMarkdownPart,
    UIMediaPart,
    UIOption,
    UIPart,
    UITablePart,
    UITextPart,
)
from rhosocial.agentplane.security.base import Principal  # noqa: E402
from rhosocial.agentplane.security.csrf.base import CsrfConfig  # noqa: E402

ADMIN = frozenset({"console.admin:admin"})

#: The six working languages the console ships catalogues for.
LOCALES = ("en", "zh_CN", "ar", "fr", "ru", "es")

#: One part per catalogued kind and the component class its macro emits.
CATALOGUED: tuple[tuple[MessagePart, str], ...] = (
    (
        UITextPart(id="ui-text", text="A sentence from the model."),
        "ui-part--text",
    ),
    (
        UIFormPart(
            id="ui-form",
            title="Invite an operator",
            fields=(UIField("email", "Email", "text"),),
            submit_label="Invite",
            action="/assistant",
        ),
        "ui-part--form",
    ),
    (
        UIConfirmPart(
            id="ui-confirm",
            prompt="Revoke the auditor role?",
            confirm_label="Revoke",
            cancel_label="Cancel",
            action="/assistant",
        ),
        "ui-part--confirm",
    ),
    (
        UIChoicePart(
            id="ui-choice",
            prompt="Which realm?",
            options=(UIOption("console", "Console"),),
            action="/assistant",
        ),
        "ui-part--choice",
    ),
    (
        UIDiffPart(id="ui-diff", label="audit.html", before="Old", after="New"),
        "ui-part--diff",
    ),
    (
        UITablePart(
            id="ui-table",
            columns=("Application", "State"),
            rows=(("ghat", "reachable"),),
        ),
        "ui-part--table",
    ),
    (
        UIErrorPart(
            id="ui-error",
            code="registry_unavailable",
            message="The registry did not answer.",
            retryable=True,
        ),
        "ui-part--error",
    ),
)


class _Registry:
    async def cards(self) -> tuple[AppCard, ...]:
        return ()


def _pages() -> ConsolePages:
    return ConsolePages(
        ConsoleSettings(admin_scope="console.admin:admin", apps=()),
        registry=_Registry(),
    )


def _admin() -> Principal:
    return Principal("alice", ADMIN, claims={})


async def _rendered(parts: tuple[MessagePart, ...], locale: str = "en") -> str:
    page = await _pages().assistant(_admin(), locale=locale, url="/assistant", parts=parts)
    assert page.status == 200
    return page.body


def test_the_catalog_is_exactly_the_kinds_the_console_renders() -> None:
    assert ConsoleUIParts.CATALOG.kinds == frozenset(
        {
            PartKind.UI_TEXT,
            PartKind.UI_FORM,
            PartKind.UI_CONFIRM,
            PartKind.UI_CHOICE,
            PartKind.UI_DIFF,
            PartKind.UI_TABLE,
            PartKind.UI_ERROR,
        }
    )
    # No markdown renderer and no media resolver are configured, so these two
    # kinds are declared out of the console's reach.
    assert not ConsoleUIParts.CATALOG.supports(PartKind.UI_MARKDOWN)
    assert not ConsoleUIParts.CATALOG.supports(PartKind.UI_MEDIA)


@pytest.mark.asyncio
@pytest.mark.parametrize("part,marker", CATALOGUED)
async def test_each_catalogued_kind_renders_its_component(part: MessagePart, marker: str) -> None:
    body = await _rendered((part,))

    assert marker in body
    # The plain branch is the downgrade: nothing catalogued may take it.
    assert "assist-part assist-part--" not in body


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "part,text",
    (
        (
            UIMediaPart(id="ui-media", media_id="sha256:1f", alt="Console screenshot"),
            "Console screenshot",
        ),
        (UIMarkdownPart(id="ui-markdown", markdown="# Heading"), "# Heading"),
    ),
)
async def test_a_kind_outside_the_catalog_renders_as_text(part: UIPart, text: str) -> None:
    body = await _rendered((part,))

    assert f'class="ui-part ui-part--{part.kind.value.removeprefix("ui_")}' not in body
    assert "ui-part--text" in body
    assert 'data-tone="notice"' in body
    assert text in body


@pytest.mark.asyncio
async def test_a_part_that_is_not_a_ui_part_keeps_its_plain_rendering() -> None:
    body = await _rendered((TextPart(id="text-1", text="Read the registry."),))

    assert 'data-part="text"' in body
    assert '<p class="assist-part__body">Read the registry.</p>' in body
    assert 'class="ui-part' not in body


@pytest.mark.asyncio
async def test_model_supplied_markup_is_escaped_not_rendered() -> None:
    body = await _rendered((UITextPart(id="ui-text", text='<script>alert("x")</script>'),))

    assert "<script>alert" not in body
    assert "&lt;script&gt;alert" in body


def test_the_panel_replaces_an_updated_part_in_place() -> None:
    panel = ConsoleAssistantPanel.of(
        (
            UITextPart(id="ui-text", text="First answer."),
            UITextPart(id="ui-text", text="Second answer."),
            TextPart(id="text-1", text="A tool note."),
        )
    )

    assert [item.kind for item in panel.parts] == ["ui_text", "text"]
    first = panel.parts[0].ui
    assert isinstance(first, UITextPart)
    assert first.text == "Second answer."


def test_a_plain_part_carries_the_prose_it_already_has() -> None:
    item = ConsolePanelPart.of(TextPart(id="text-1", text="Step 1: read the registry."))

    assert item.ui is None
    assert item.kind == "text"
    assert item.text == "Step 1: read the registry."


def test_the_webui_macros_are_a_second_search_root() -> None:
    loader = _pages().environment("en").loader

    assert loader.searchpath[0] == str(TEMPLATES_DIR)
    assert loader.searchpath[1] == str(WebUIAssets.macros_directory())


@pytest.mark.asyncio
async def test_every_language_renders_the_panel_and_arabic_is_right_to_left() -> None:
    parts = (
        UITextPart(id="ui-text", text="Two applications answered."),
        UIErrorPart(id="ui-error", code="registry_unavailable", message="No answer."),
    )
    for locale in LOCALES:
        body = await _rendered(parts, locale=locale)
        assert "ui-part--text" in body
        assert "ui-part--error" in body
        if locale == "ar":
            assert 'dir="rtl"' in body


@pytest.mark.asyncio
async def test_an_empty_panel_says_so() -> None:
    body = await _rendered(())

    assert "The assistant has not produced any parts yet." in body


def test_the_adapter_serves_the_panel() -> None:
    async def resolver(request: object) -> Principal | None:
        return Principal("alice", ADMIN, claims={})

    application = FastApiConsole(
        ConsoleSettings(admin_scope="console.admin:admin", apps=()),
        registry=_Registry(),
        identity_resolver=resolver,
        csrf=CsrfConfig(),
    ).build()

    response = TestClient(application).get("/assistant")

    assert response.status_code == 200
    assert "assistant-panel" in response.text
    assert "The assistant has not produced any parts yet." in response.text
