# tests/unit/test_assist_next_steps.py
"""Next-step candidates: bounds, de-duplication and the deterministic port."""

from __future__ import annotations

import inspect
from dataclasses import replace

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    CommandRegistry,
    DeterministicNextStepProvider,
    NextStepContext,
    NextStepProvider,
    NextStepRule,
    NextStepSet,
    NextStepSource,
    NextStepSuggestion,
    NextStepTrigger,
)

from .assist_samples import json_round_trip, sample_command_spec


def _registry(*command_ids: str) -> CommandRegistry:
    return CommandRegistry(
        commands=tuple(
            replace(sample_command_spec(), id=command_id, label_key=f"command.{command_id}")
            for command_id in command_ids
        )
    )


def _context(**changes) -> NextStepContext:
    base = NextStepContext(
        has_messages=True,
        last_turn_succeeded=True,
        block_count=3,
        has_tools=True,
        enabled_command_ids=frozenset({"outline", "summarize"}),
        long_session=True,
    )
    return replace(base, **changes)


def _rules() -> tuple[NextStepRule, ...]:
    return (
        NextStepRule(
            command_id="outline",
            trigger=NextStepTrigger.BLOCKS,
            prompt="Draft an outline of the document.",
        ),
        NextStepRule(
            command_id="summarize",
            trigger=NextStepTrigger.LONG_SESSION,
            prompt="Summarize the conversation so far.",
        ),
    )


def _provider() -> DeterministicNextStepProvider:
    return DeterministicNextStepProvider(registry=_registry("outline", "summarize"), rules=_rules())


def test_suggestion_round_trips_with_its_command() -> None:
    suggestion = NextStepSuggestion(
        label="command.outline",
        prompt="Draft an outline.",
        command_id="outline",
        source=NextStepSource.DETERMINISTIC,
    )
    assert json_round_trip(suggestion, NextStepSuggestion.from_json) == suggestion


def test_model_suggestion_round_trips_without_a_command() -> None:
    suggestion = NextStepSuggestion(
        label="Try another tone",
        prompt="Rewrite it more formally.",
        source=NextStepSource.MODEL,
    )
    assert json_round_trip(suggestion, NextStepSuggestion.from_json) == suggestion


def test_suggestion_rejects_unknown_fields() -> None:
    payload = NextStepSuggestion(label="a", prompt="b").to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        NextStepSuggestion.from_json(payload)


def test_suggestion_accepts_the_exact_bounds() -> None:
    suggestion = NextStepSuggestion(
        label="x" * NextStepSuggestion.MAX_LABEL_CHARS,
        prompt="y" * NextStepSuggestion.MAX_PROMPT_CHARS,
    )
    assert len(suggestion.label) == NextStepSuggestion.MAX_LABEL_CHARS
    assert len(suggestion.prompt) == NextStepSuggestion.MAX_PROMPT_CHARS


@pytest.mark.parametrize(
    "change",
    [
        {"label": ""},
        {"label": "x" * 81},
        {"label": "two\nlines"},
        {"label": "control\x07"},
        {"prompt": ""},
        {"prompt": "x" * 501},
        {"prompt": "nul\x00here"},
        {"command_id": ""},
        {"command_id": "x" * 129},
        {"command_id": 1},
        {"source": "deterministic"},
    ],
)
def test_suggestion_validates_its_fields(change: dict) -> None:
    values = {"label": "a", "prompt": "b", **change}
    with pytest.raises(ValidationError):
        NextStepSuggestion(**values)


def test_set_dedupes_by_prompt_and_keeps_order() -> None:
    first = NextStepSuggestion(label="first", prompt="same")
    second = NextStepSuggestion(label="second", prompt="other")
    duplicate = NextStepSuggestion(label="duplicate", prompt="same", command_id="x")
    steps = NextStepSet(suggestions=(first, second, duplicate))
    assert steps.prompts() == ("same", "other")
    assert steps.labels() == ("first", "second")
    assert len(steps) == 2


def test_set_is_bounded_to_four() -> None:
    suggestions = tuple(
        NextStepSuggestion(label=f"l{index}", prompt=f"p{index}") for index in range(6)
    )
    steps = NextStepSet(suggestions=suggestions)
    assert steps.prompts() == ("p0", "p1", "p2", "p3")


def test_set_may_be_empty() -> None:
    steps = NextStepSet()
    assert steps.suggestions == ()
    assert steps.labels() == ()
    assert steps.prompts() == ()
    assert len(steps) == 0
    assert json_round_trip(steps, NextStepSet.from_json) == steps


def test_set_rejects_non_suggestions() -> None:
    with pytest.raises(ValidationError):
        NextStepSet(suggestions=("not a suggestion",))


def test_set_round_trips() -> None:
    steps = NextStepSet(
        suggestions=(
            NextStepSuggestion(label="a", prompt="b"),
            NextStepSuggestion(label="c", prompt="d", source=NextStepSource.MODEL),
        )
    )
    assert json_round_trip(steps, NextStepSet.from_json) == steps


def test_set_rejects_unknown_fields() -> None:
    payload = NextStepSet().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        NextStepSet.from_json(payload)


def test_context_defaults_describe_no_session() -> None:
    context = NextStepContext()
    assert not context.has_messages
    assert not context.last_turn_succeeded
    assert context.block_count == 0
    assert not context.has_tools
    assert context.enabled_command_ids == frozenset()
    assert not context.long_session


def test_context_round_trips() -> None:
    context = _context()
    assert json_round_trip(context, NextStepContext.from_json) == context


def test_context_json_sorts_command_ids() -> None:
    context = _context(enabled_command_ids=frozenset({"b", "a"}))
    assert context.to_json()["enabled_command_ids"] == ["a", "b"]


def test_context_rejects_unknown_fields() -> None:
    payload = _context().to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        NextStepContext.from_json(payload)


@pytest.mark.parametrize(
    "change",
    [
        {"has_messages": "yes"},
        {"last_turn_succeeded": 1},
        {"block_count": -1},
        {"block_count": NextStepContext.MAX_BLOCKS + 1},
        {"block_count": True},
        {"has_tools": 0},
        {"long_session": None},
        {"enabled_command_ids": "outline"},
        {"enabled_command_ids": frozenset({""})},
        {"enabled_command_ids": frozenset({"x" * 129})},
        {"enabled_command_ids": frozenset(f"c{index}" for index in range(257))},
    ],
)
def test_context_validates_its_fields(change: dict) -> None:
    with pytest.raises(ValidationError):
        _context(**change)


def test_answered_trigger_needs_a_successful_turn() -> None:
    assert NextStepTrigger.ANSWERED.matches(_context())
    assert not NextStepTrigger.ANSWERED.matches(_context(last_turn_succeeded=False))
    assert not NextStepTrigger.ANSWERED.matches(_context(has_messages=False))


def test_fact_triggers_read_their_fact() -> None:
    assert NextStepTrigger.LONG_SESSION.matches(_context(long_session=True))
    assert not NextStepTrigger.LONG_SESSION.matches(_context(long_session=False))
    assert NextStepTrigger.BLOCKS.matches(_context(block_count=1))
    assert not NextStepTrigger.BLOCKS.matches(_context(block_count=0))
    assert NextStepTrigger.TOOLS.matches(_context(has_tools=True))
    assert not NextStepTrigger.TOOLS.matches(_context(has_tools=False))


def test_trigger_needs_a_context() -> None:
    with pytest.raises(ValidationError):
        NextStepTrigger.ANSWERED.matches("context")


def test_rule_validates_its_fields() -> None:
    with pytest.raises(ValidationError):
        NextStepRule(command_id="", trigger=NextStepTrigger.ANSWERED, prompt="p")
    with pytest.raises(ValidationError):
        NextStepRule(command_id="outline", trigger="answered", prompt="p")
    with pytest.raises(ValidationError):
        NextStepRule(command_id="outline", trigger=NextStepTrigger.ANSWERED, prompt="")
    with pytest.raises(ValidationError):
        NextStepRule(command_id="outline", trigger=NextStepTrigger.ANSWERED, prompt="x" * 501)


async def test_provider_proposes_the_rule_commands() -> None:
    steps = await _provider().suggest(_context())
    assert steps.prompts() == (
        "Draft an outline of the document.",
        "Summarize the conversation so far.",
    )
    assert steps.labels() == ("command.outline", "command.summarize")
    assert [suggestion.command_id for suggestion in steps.suggestions] == [
        "outline",
        "summarize",
    ]
    assert all(
        suggestion.source is NextStepSource.DETERMINISTIC for suggestion in steps.suggestions
    )


async def test_provider_returns_nothing_without_a_successful_answer() -> None:
    provider = _provider()
    assert await provider.suggest(_context(has_messages=False)) == NextStepSet()
    assert await provider.suggest(_context(last_turn_succeeded=False)) == NextStepSet()


async def test_provider_returns_nothing_for_an_empty_catalogue() -> None:
    provider = DeterministicNextStepProvider(registry=CommandRegistry.standard(), rules=_rules())
    assert await provider.suggest(_context()) == NextStepSet()


async def test_provider_only_proposes_enabled_commands() -> None:
    steps = await _provider().suggest(_context(enabled_command_ids=frozenset({"outline"})))
    assert steps.labels() == ("command.outline",)


async def test_provider_skips_rules_of_missing_commands() -> None:
    provider = DeterministicNextStepProvider(registry=_registry("summarize"), rules=_rules())
    steps = await provider.suggest(_context())
    assert steps.labels() == ("command.summarize",)


async def test_provider_respects_triggers() -> None:
    provider = _provider()
    assert await provider.suggest(_context(block_count=0, long_session=False)) == NextStepSet()
    assert (await provider.suggest(_context(block_count=0))).labels() == ("command.summarize",)
    assert (await provider.suggest(_context(long_session=False))).labels() == ("command.outline",)


async def test_provider_is_deterministic() -> None:
    provider = _provider()
    first = await provider.suggest(_context())
    second = await provider.suggest(_context())
    assert first == second
    assert first.to_json() == second.to_json()


async def test_provider_bounds_its_output() -> None:
    registry = _registry("c0", "c1", "c2", "c3", "c4")
    rules = tuple(
        NextStepRule(
            command_id=f"c{index}",
            trigger=NextStepTrigger.ANSWERED,
            prompt=f"p{index}",
        )
        for index in range(5)
    )
    provider = DeterministicNextStepProvider(registry=registry, rules=rules)
    steps = await provider.suggest(
        _context(enabled_command_ids=frozenset(f"c{index}" for index in range(5)))
    )
    assert steps.prompts() == ("p0", "p1", "p2", "p3")


async def test_provider_refuses_a_label_key_beyond_the_bound() -> None:
    registry = CommandRegistry(
        commands=(replace(sample_command_spec(), id="outline", label_key="x" * 81),)
    )
    provider = DeterministicNextStepProvider(
        registry=registry,
        rules=(
            NextStepRule(
                command_id="outline",
                trigger=NextStepTrigger.ANSWERED,
                prompt="Draft an outline.",
            ),
        ),
    )
    with pytest.raises(ValidationError):
        await provider.suggest(_context())


def test_provider_satisfies_the_port() -> None:
    provider = DeterministicNextStepProvider(registry=_registry("outline"))
    assert isinstance(provider, NextStepProvider)
    assert not isinstance(object(), NextStepProvider)
    assert inspect.iscoroutinefunction(NextStepProvider.suggest)
    assert inspect.iscoroutinefunction(DeterministicNextStepProvider.suggest)


async def test_provider_needs_a_context() -> None:
    provider = DeterministicNextStepProvider(registry=_registry("outline"))
    with pytest.raises(ValidationError):
        await provider.suggest("context")


def test_provider_validates_its_declarations() -> None:
    with pytest.raises(ValidationError):
        DeterministicNextStepProvider(registry="outline")
    with pytest.raises(ValidationError):
        DeterministicNextStepProvider(registry=CommandRegistry(), rules=("outline",))
