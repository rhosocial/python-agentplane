# tests/unit/test_assist_commands.py
"""Fixed command declarations, their catalogue and the skill loader."""

from __future__ import annotations

from dataclasses import FrozenInstanceError, replace

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    CommandPart,
    CommandPartKind,
    CommandRegistry,
    CommandRun,
    CommandSpec,
    PromptTrust,
    SkillTool,
    ToolCall,
    ToolState,
)

from .assist_samples import json_round_trip, sample_command_spec


def _registry() -> CommandRegistry:
    return CommandRegistry(commands=(sample_command_spec(),))


def _second_command() -> CommandSpec:
    return replace(sample_command_spec(), id="summarize", tools=frozenset())


def _schema_command() -> CommandSpec:
    return replace(
        sample_command_spec(),
        output_schema={
            "type": "object",
            "properties": {
                "title": {"type": "string", "minLength": 1, "maxLength": 10},
                "level": {"type": "integer", "minimum": 1, "maximum": 3},
                "kind": {"enum": ["a", "b"]},
            },
            "required": ["title"],
            "additionalProperties": False,
        },
    )


def test_command_spec_round_trips() -> None:
    spec = sample_command_spec()
    assert json_round_trip(spec, CommandSpec.from_json) == spec


def test_command_spec_rejects_unknown_fields() -> None:
    payload = sample_command_spec().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        CommandSpec.from_json(payload)


def test_command_tools_serialise_sorted() -> None:
    one = replace(sample_command_spec(), tools=frozenset({"b", "a"}))
    two = replace(sample_command_spec(), tools=frozenset({"a", "b"}))
    assert one.to_json()["tools"] == ["a", "b"] == two.to_json()["tools"]


@pytest.mark.parametrize(
    "change",
    [
        {"id": ""},
        {"label_key": ""},
        {"required_scope": ""},
        {"prompt_template": ""},
        {"max_context_chars": 0},
        {"tools": frozenset({""})},
        {"description_key": 1},
    ],
)
def test_command_spec_validates_its_fields(change: dict) -> None:
    with pytest.raises(ValidationError):
        replace(sample_command_spec(), **change)


def test_command_schema_must_be_json_native() -> None:
    with pytest.raises(TypeError):
        replace(sample_command_spec(), output_schema={1: "not a string key"})


def test_command_output_schema_is_a_copy() -> None:
    schema = {"type": "object"}
    command = replace(sample_command_spec(), output_schema=schema)
    schema["type"] = "array"
    assert command.output_schema == {"type": "object"}


@pytest.mark.parametrize(
    "template",
    [
        "{unknown}",
        "{}",
        "{0}",
        "{context.attr}",
        "{context[0]}",
        "{context!r}",
        "{context:>4}",
        "{context} and {context}",
        "{unclosed",
    ],
)
def test_command_template_accepts_only_the_documented_placeholders(template: str) -> None:
    with pytest.raises(ValidationError):
        replace(sample_command_spec(), prompt_template=template)


def test_command_template_allows_escaped_braces() -> None:
    spec = replace(sample_command_spec(), prompt_template="Use {{json}} with {context}.")
    assert spec.render(context="the article") == "Use {json} with the article."


def test_command_render_fills_both_slots() -> None:
    spec = sample_command_spec()
    assert spec.render(context="CONTEXT", user_input="INPUT") == (
        "Outline the article in CONTEXT. The reader asked: INPUT"
    )


def test_command_description_key_defaults_empty_and_round_trips() -> None:
    spec = sample_command_spec()
    assert spec.description_key == ""
    described = replace(spec, description_key="command.outline.description")
    assert CommandSpec.from_json(described.to_json()) == described


def test_command_spec_reads_payloads_without_description_key() -> None:
    payload = sample_command_spec().to_json()
    del payload["description_key"]
    assert CommandSpec.from_json(payload) == sample_command_spec()


def test_command_registry_finds_by_id() -> None:
    registry = _registry()
    assert registry.find("outline") == sample_command_spec()
    assert registry.find("missing") is None
    assert registry.command("outline").id == "outline"
    with pytest.raises(KeyError):
        registry.command("missing")


def test_command_registry_rejects_duplicate_ids() -> None:
    spec = sample_command_spec()
    with pytest.raises(ValidationError):
        CommandRegistry(commands=(spec, spec))


def test_command_registry_holds_only_specs() -> None:
    with pytest.raises(ValidationError):
        CommandRegistry(commands=("outline",))


def test_command_registry_without_only_hides() -> None:
    registry = CommandRegistry(commands=(sample_command_spec(), _second_command()))
    hidden = registry.without("outline")
    assert hidden.ids == ("summarize",)
    assert set(hidden.ids) < set(registry.ids)
    assert registry.ids == ("outline", "summarize")
    assert registry.without() == registry
    with pytest.raises(KeyError):
        registry.without("missing")


def test_command_registry_read_only_lists_tool_free_commands() -> None:
    registry = CommandRegistry(commands=(sample_command_spec(), _second_command()))
    assert [command.id for command in registry.read_only()] == ["summarize"]


def test_command_registry_standard_is_empty() -> None:
    registry = CommandRegistry.standard()
    assert registry.ids == ()
    assert not registry
    assert len(registry) == 0


def test_command_catalogue_is_frozen() -> None:
    registry = _registry()
    with pytest.raises(FrozenInstanceError):
        registry.commands = ()
    with pytest.raises(FrozenInstanceError):
        registry.commands[0].id = "other"


def test_command_registry_round_trips() -> None:
    registry = CommandRegistry(commands=(sample_command_spec(), _second_command()))
    assert CommandRegistry.from_json(registry.to_json()) == registry


def test_command_registry_rejects_unknown_fields() -> None:
    payload = _registry().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        CommandRegistry.from_json(payload)


def test_skill_tool_publishes_ids_and_descriptions_only() -> None:
    tool = SkillTool(registry=_registry())
    spec = tool.spec()
    assert spec.name == "skill"
    assert "- outline: command.outline" in spec.description
    assert "Outline the article" not in spec.description
    assert "Outline the article" not in str(spec.schema)


def test_skill_tool_prefers_the_description_key() -> None:
    described = replace(sample_command_spec(), description_key="command.outline.description")
    tool = SkillTool(registry=CommandRegistry(commands=(described,)))
    assert "- outline: command.outline.description" in tool.spec().description


def test_skill_tool_declaration_lists_only_enabled_ids() -> None:
    registry = CommandRegistry(commands=(sample_command_spec(), _second_command()))
    tool = SkillTool(registry=registry.without("outline"))
    assert tool.spec().schema["properties"]["id"]["enum"] == ["summarize"]


def test_skill_tool_load_is_delimited_and_describes_slots() -> None:
    loaded = SkillTool(registry=_registry()).load("outline")
    assert loaded.startswith(SkillTool.BEGIN.format(id="outline"))
    assert loaded.endswith(SkillTool.END.format(id="outline"))
    assert "(the context provided with this skill)" in loaded
    assert "(the user's request, if any)" in loaded


def test_skill_tool_load_returns_the_template_once() -> None:
    command = replace(sample_command_spec(), prompt_template="Outline the article.")
    loaded = SkillTool(registry=CommandRegistry(commands=(command,))).load("outline")
    assert loaded.count("Outline the article.") == 1


def test_skill_tool_load_refuses_unknown_and_hidden_skills() -> None:
    registry = _registry()
    tool = SkillTool(registry=registry)
    with pytest.raises(KeyError):
        tool.load("missing")
    hidden = SkillTool(registry=registry.without("outline"))
    with pytest.raises(KeyError):
        hidden.load("outline")
    assert hidden.spec().schema["properties"]["id"]["enum"] == []


def test_skill_tool_invoke_maps_refusal_to_outcome() -> None:
    tool = SkillTool(registry=_registry())
    refused = tool.invoke(ToolCall(call_id="call-1", name="skill", arguments={"id": "missing"}))
    assert refused.state is ToolState.REFUSED
    bare = tool.invoke(ToolCall(call_id="call-2", name="skill"))
    assert bare.state is ToolState.REFUSED
    loaded = tool.invoke(ToolCall(call_id="call-3", name="skill", arguments={"id": "outline"}))
    assert loaded.succeeded
    assert loaded.data == {"skill": "outline"}


def test_skill_tool_needs_a_registry() -> None:
    with pytest.raises(ValidationError):
        SkillTool(registry="outline")


def test_command_part_trust_follows_its_kind() -> None:
    assert CommandPart(kind=CommandPartKind.COMMAND, text="x").trust is PromptTrust.SERVER_DATA
    assert CommandPart(kind=CommandPartKind.CONTEXT, text="x").trust is PromptTrust.UNTRUSTED
    assert CommandPart(kind=CommandPartKind.INPUT, text="x").trust is PromptTrust.UNTRUSTED
    with pytest.raises(ValidationError):
        CommandPart(kind="context", text="x")


@pytest.mark.parametrize(
    "change",
    [
        {"command": "outline"},
        {"context": 1},
        {"user_input": 1},
    ],
)
def test_command_run_validates_its_fields(change: dict) -> None:
    values = {"command": sample_command_spec(), **change}
    with pytest.raises(ValidationError):
        CommandRun(**values)


def test_command_run_labels_every_part_with_its_trust() -> None:
    run = CommandRun(command=sample_command_spec(), context="article text", user_input="be brief")
    parts = run.parts()
    assert [part.kind for part in parts] == [
        CommandPartKind.COMMAND,
        CommandPartKind.CONTEXT,
        CommandPartKind.COMMAND,
        CommandPartKind.INPUT,
    ]
    assert parts[0].trust is PromptTrust.SERVER_DATA
    assert parts[1].trust is PromptTrust.UNTRUSTED
    assert parts[3].trust is PromptTrust.UNTRUSTED
    prompt = run.prompt()
    assert "[command | server data]" in prompt
    assert "[context | untrusted content]" in prompt
    assert "[input | untrusted content]" in prompt


def test_command_run_context_is_optional() -> None:
    run = CommandRun(command=sample_command_spec())
    assert {part.kind for part in run.parts()} == {CommandPartKind.COMMAND}


def test_command_run_appends_context_the_template_does_not_name() -> None:
    command = replace(sample_command_spec(), prompt_template="Outline the article.")
    run = CommandRun(command=command, context="article text")
    assert [part.kind for part in run.parts()] == [
        CommandPartKind.COMMAND,
        CommandPartKind.CONTEXT,
    ]


def test_command_run_clips_context_to_the_allowance() -> None:
    command = replace(sample_command_spec(), max_context_chars=300)
    run = CommandRun(command=command, context="x" * 1000)
    assert len(run.prompt()) <= 300
    bounded = run.bounded_context()
    assert bounded.startswith(CommandRun.CLIP_MARKER)
    assert bounded.endswith("x")
    assert len(bounded) < 1000


def test_command_run_keeps_a_context_that_already_fits() -> None:
    run = CommandRun(command=sample_command_spec(), context="short")
    assert run.bounded_context() == "short"


def test_command_run_rejects_instructions_and_input_over_the_allowance() -> None:
    command = replace(sample_command_spec(), max_context_chars=20)
    with pytest.raises(ValidationError):
        CommandRun(command=command, user_input="y" * 100)


def test_command_run_parses_valid_output() -> None:
    run = CommandRun(command=_schema_command())
    assert run.parse_output({"title": "ok"}) == {"title": "ok"}
    assert run.parse_output('{"title": "ok", "level": 2, "kind": "a"}') == {
        "title": "ok",
        "level": 2,
        "kind": "a",
    }


@pytest.mark.parametrize(
    "payload",
    [
        "not json",
        "[1]",
        '"just a string"',
        '{"level": 1}',
        '{"title": ""}',
        '{"title": "far too long indeed"}',
        '{"title": 1}',
        '{"title": "ok", "level": 9}',
        '{"title": "ok", "level": true}',
        '{"title": "ok", "kind": "c"}',
        '{"title": "ok", "extra": 1}',
    ],
)
def test_command_run_rejects_invalid_output(payload: str) -> None:
    with pytest.raises(ValidationError):
        CommandRun(command=_schema_command()).parse_output(payload)


def test_command_run_reports_schema_problems() -> None:
    with pytest.raises(ValidationError) as caught:
        CommandRun(command=_schema_command()).parse_output({"title": "", "extra": 1})
    problems = caught.value.details["problems"]
    assert any("shorter than 1" in problem for problem in problems)
    assert any("unexpected field" in problem for problem in problems)


def test_command_run_without_schema_accepts_any_object() -> None:
    command = replace(sample_command_spec(), output_schema={})
    run = CommandRun(command=command)
    assert run.parse_output('{"anything": 1}') == {"anything": 1}
    with pytest.raises(ValidationError):
        run.parse_output("[]")


def test_command_run_validates_nested_items() -> None:
    command = replace(
        sample_command_spec(),
        output_schema={
            "type": "object",
            "properties": {
                "blocks": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {"id": {"type": "string"}},
                        "required": ["id"],
                    },
                }
            },
        },
    )
    run = CommandRun(command=command)
    assert run.parse_output({"blocks": [{"id": "b1"}]}) == {"blocks": [{"id": "b1"}]}
    with pytest.raises(ValidationError):
        run.parse_output({"blocks": [{"id": 1}]})
    with pytest.raises(ValidationError):
        run.parse_output({"blocks": [{}]})
