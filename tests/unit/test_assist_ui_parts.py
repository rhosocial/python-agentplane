# tests/unit/test_assist_ui_parts.py
"""UI presentation parts: round trip, validation, registry and catalog."""

from __future__ import annotations

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    MessagePart,
    PartKind,
    UICatalog,
    UIChoicePart,
    UIConfirmPart,
    UIField,
    UIFormPart,
    UIOption,
    UITablePart,
    UITextPart,
)
from rhosocial.agentplane.assist.conversation import PART_TYPES, UIPart

from .assist_samples import json_round_trip, sample_parts

UI_KINDS: tuple[PartKind, ...] = tuple(kind for kind in PartKind if kind.value.startswith("ui_"))


@pytest.fixture()
def full_catalog() -> UICatalog:
    return UICatalog(kinds=frozenset(UI_KINDS))


@pytest.mark.parametrize("kind", UI_KINDS)
def test_every_ui_kind_has_a_ui_part_class(kind: PartKind) -> None:
    assert issubclass(PART_TYPES[kind], UIPart)


@pytest.mark.parametrize("kind", UI_KINDS)
def test_every_ui_kind_round_trips(kind: PartKind) -> None:
    part = sample_parts()[kind]
    assert json_round_trip(part, MessagePart.from_json) == part


@pytest.mark.parametrize("kind", UI_KINDS)
def test_every_ui_kind_rejects_unknown_fields(kind: PartKind) -> None:
    payload = sample_parts()[kind].to_json()
    payload["unexpected"] = "no"
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)


@pytest.mark.parametrize("kind", UI_KINDS)
def test_every_ui_kind_rejects_a_missing_field(kind: PartKind) -> None:
    payload = sample_parts()[kind].to_json()
    del payload["id"]
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)


def test_an_unknown_part_kind_is_rejected() -> None:
    payload = sample_parts()[PartKind.TEXT].to_json()
    payload["kind"] = "ui_unknown"
    with pytest.raises(ValueError):
        MessagePart.from_json(payload)
    with pytest.raises(ValueError):
        PartKind("ui_unknown")


def test_the_part_registry_has_exactly_one_class_per_kind() -> None:
    assert set(PART_TYPES) == set(PartKind)
    assert len(set(PART_TYPES.values())) == len(PART_TYPES)
    for kind, part_type in PART_TYPES.items():
        assert part_type.kind is kind


def test_text_part_validates_its_tone() -> None:
    with pytest.raises(ValidationError):
        UITextPart(id="p", text="x", tone="loud")


def test_form_part_validates_its_fields() -> None:
    with pytest.raises(ValidationError):
        UIFormPart(
            id="p",
            title="T",
            action="a",
            fields=(UIField(name="x", label="X"), UIField(name="x", label="Again")),
        )
    with pytest.raises(ValidationError):
        UIFormPart(id="p", title="", action="a", fields=(UIField(name="x", label="X"),))
    with pytest.raises(ValidationError):
        UIFormPart(id="p", title="T", action="", fields=(UIField(name="x", label="X"),))
    with pytest.raises(ValidationError):
        UIFormPart(id="p", title="T", action="a")


def test_choice_part_validates_its_options() -> None:
    with pytest.raises(ValidationError):
        UIChoicePart(id="p", prompt="Pick", action="a", options=())
    with pytest.raises(ValidationError):
        UIChoicePart(
            id="p",
            prompt="Pick",
            action="a",
            options=(UIOption(value="v", label="A"), UIOption(value="v", label="B")),
        )


def test_table_part_requires_rectangular_rows() -> None:
    with pytest.raises(ValidationError):
        UITablePart(id="p", columns=("a", "b"), rows=(("1",),))
    with pytest.raises(ValidationError):
        UITablePart(id="p", columns=(), rows=())
    with pytest.raises(ValidationError):
        UITablePart(id="p", columns=("a", "a"))


def test_confirm_part_values_must_be_json_native() -> None:
    with pytest.raises(TypeError):
        UIConfirmPart(id="p", prompt="Q?", action="a", values={"bad": object()})


def test_field_and_option_validate_themselves() -> None:
    with pytest.raises(ValidationError):
        UIField(name="", label="X")
    with pytest.raises(ValidationError):
        UIField(name="x", label="X", field_type="range")
    with pytest.raises(ValidationError):
        UIOption(value="", label="X")


def test_field_and_option_round_trip() -> None:
    field = UIField(name="title", label="Title", field_type="textarea")
    option = UIOption(value="formal", label="Formal")
    assert json_round_trip(field, UIField.from_json) == field
    assert json_round_trip(option, UIOption.from_json) == option


def test_field_rejects_unknown_json_fields() -> None:
    payload = UIField(name="x", label="X").to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        UIField.from_json(payload)


def test_catalog_supports_only_its_kinds(full_catalog: UICatalog) -> None:
    for kind in UI_KINDS:
        assert full_catalog.supports(kind)
    assert not full_catalog.supports(PartKind.TEXT)


def test_catalog_rejects_non_ui_kinds() -> None:
    with pytest.raises(ValidationError):
        UICatalog(kinds=frozenset({PartKind.TEXT}))


def test_catalog_is_a_value_object() -> None:
    left = UICatalog(kinds=frozenset({PartKind.UI_TEXT}))
    right = UICatalog(kinds=frozenset({PartKind.UI_TEXT}))
    assert left == right
    assert hash(left) == hash(right)


def test_catalog_prompt_fragment_lists_only_its_kinds() -> None:
    fragment = UICatalog(kinds=frozenset({PartKind.UI_TEXT})).prompt_fragment()
    assert PartKind.UI_TEXT.value in fragment
    assert PartKind.UI_TABLE.value not in fragment
    assert "UIField" not in fragment


def test_catalog_prompt_fragment_shows_field_shapes() -> None:
    catalog = UICatalog(kinds=frozenset({PartKind.UI_FORM, PartKind.UI_CHOICE}))
    fragment = catalog.prompt_fragment()
    assert "- ui_form: id: str, finished: bool, title: str" in fragment
    assert "UIField:" in fragment
    assert "UIOption:" in fragment


def test_empty_catalog_prompt_fragment() -> None:
    assert UICatalog(kinds=frozenset()).prompt_fragment() == (
        "No UI parts can be rendered on this surface."
    )
