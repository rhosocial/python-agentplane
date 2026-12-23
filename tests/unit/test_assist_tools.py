# tests/unit/test_assist_tools.py
"""Tool declarations, the registry's authorisation and the executor protocols."""

from __future__ import annotations

from uuid import UUID

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    AsyncToolExecutor,
    ChangeCard,
    ToolAuthorizer,
    ToolBudget,
    ToolCall,
    ToolCallDisplay,
    ToolExecutor,
    ToolOutcome,
    ToolRegistry,
    ToolSpec,
    ToolState,
)

from .assist_samples import (
    json_round_trip,
    sample_tool_budget,
    sample_tool_spec,
)


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (ToolCall(call_id="c-1", name="outline", arguments={"limit": 3}), ToolCall.from_json),
        (ToolOutcome.ok("done", data={"count": 1}), ToolOutcome.from_json),
        (ToolOutcome.failed("boom"), ToolOutcome.from_json),
        (ToolOutcome.refused("scope"), ToolOutcome.from_json),
        (ChangeCard(label="edited", added=2, removed=1, diff_ref="d-1"), ChangeCard.from_json),
        (ToolCallDisplay(title="outline", preview="limit=3"), ToolCallDisplay.from_json),
        (
            ToolCallDisplay(
                title="edited",
                preview="2 blocks",
                state=ToolState.COMPLETED,
                change=ChangeCard(label="2 blocks edited", added=4, removed=1),
            ),
            ToolCallDisplay.from_json,
        ),
        (sample_tool_spec(), ToolSpec.from_json),
        (sample_tool_budget(), ToolBudget.from_json),
    ],
)
def test_every_tool_member_round_trips(value, decoder) -> None:
    assert json_round_trip(value, decoder) == value


@pytest.mark.parametrize(
    ("value", "decoder"),
    [
        (ToolCall(call_id="c-1", name="outline"), ToolCall.from_json),
        (ToolOutcome.ok("done"), ToolOutcome.from_json),
        (ChangeCard(label="edited"), ChangeCard.from_json),
        (ToolCallDisplay(title="outline", preview="limit=3"), ToolCallDisplay.from_json),
        (sample_tool_spec(), ToolSpec.from_json),
        (sample_tool_budget(), ToolBudget.from_json),
    ],
)
def test_every_tool_member_rejects_unknown_fields(value, decoder) -> None:
    payload = value.to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        decoder(payload)


def test_tool_state_values_are_pinned() -> None:
    assert [state.value for state in ToolState] == [
        "pending",
        "running",
        "completed",
        "error",
        "refused",
    ]


def test_tool_state_terminals() -> None:
    assert ToolState.COMPLETED.terminal
    assert ToolState.ERROR.terminal
    assert ToolState.REFUSED.terminal
    assert not ToolState.PENDING.terminal
    assert not ToolState.RUNNING.terminal


def test_tool_state_machine() -> None:
    assert ToolState.PENDING.can_move_to(ToolState.RUNNING)
    assert ToolState.PENDING.can_move_to(ToolState.REFUSED)
    assert ToolState.RUNNING.can_move_to(ToolState.COMPLETED)
    assert ToolState.RUNNING.can_move_to(ToolState.ERROR)
    assert not ToolState.COMPLETED.can_move_to(ToolState.RUNNING)
    assert not ToolState.REFUSED.can_move_to(ToolState.RUNNING)
    assert ToolState.terminal_values() == frozenset(
        {ToolState.COMPLETED, ToolState.ERROR, ToolState.REFUSED}
    )


def test_tool_outcomes_are_three_states() -> None:
    assert ToolOutcome.ok("fine").state is ToolState.COMPLETED
    assert ToolOutcome.failed("boom").state is ToolState.ERROR
    assert ToolOutcome.refused("no scope").state is ToolState.REFUSED
    assert ToolOutcome.ok("fine").succeeded
    assert not ToolOutcome.failed("boom").succeeded


@pytest.mark.parametrize(
    "kwargs",
    [
        {"state": ToolState.RUNNING},
        {"state": ToolState.COMPLETED, "error": "unexpected"},
        {"state": ToolState.ERROR},
    ],
)
def test_invalid_tool_outcomes_are_rejected(kwargs: dict) -> None:
    with pytest.raises(ValidationError):
        ToolOutcome(**kwargs)


def test_tool_call_requires_a_provider_safe_name() -> None:
    with pytest.raises(ValidationError):
        ToolCall(call_id="c-1", name="bad name")
    with pytest.raises(ValidationError):
        ToolCall(call_id="", name="outline")


def test_tool_call_rejects_non_native_arguments() -> None:
    with pytest.raises(TypeError):
        ToolCall(call_id="c-1", name="outline", arguments={"at": UUID(int=1)})


def test_display_factory_flattens_and_truncates() -> None:
    display = ToolCallDisplay.for_call("  outline\n article ", "line one\nline two " + "x" * 500)
    assert display.title == "outline article"
    assert "\n" not in display.preview
    assert len(display.preview) <= 160


def test_display_rejects_multiline_or_oversized_text() -> None:
    with pytest.raises(ValidationError):
        ToolCallDisplay(title="a\nb", preview="p")
    with pytest.raises(ValidationError):
        ToolCallDisplay(title="t", preview="a\nb")
    with pytest.raises(ValidationError):
        ToolCallDisplay(title="t", preview="x" * 161)


def test_budget_spends_into_a_new_budget() -> None:
    budget = ToolBudget(calls=2, seconds=10.0, result_chars=8)
    spent = budget.spend(calls=1, seconds=4.0)
    assert spent == ToolBudget(calls=1, seconds=6.0, result_chars=8)
    assert budget.calls == 2  # frozen: the original is untouched
    assert budget.spend(calls=5).calls == 0


def test_budget_exhaustion() -> None:
    assert ToolBudget(calls=0).exhausted
    assert ToolBudget(calls=1, seconds=0.0).exhausted
    assert not ToolBudget(calls=1, seconds=1.0).exhausted


def test_budget_bounds_tool_results() -> None:
    budget = ToolBudget(result_chars=20)
    bounded = budget.bound("x" * 100)
    assert len(bounded) == 20
    assert bounded.endswith("[truncated]")
    assert budget.bound("short") == "short"


class _Authorizer:
    """Records the decisions asked of it and answers a fixed way."""

    def __init__(self, allowed: bool) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, frozenset[str]]] = []

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool:
        self.calls.append((subject, scopes))
        return self.allowed


def _registry(allowed: bool) -> tuple[ToolRegistry, _Authorizer]:
    authorizer = _Authorizer(allowed)
    registry = ToolRegistry(specs={"outline": sample_tool_spec()}, authorizer=authorizer)
    return registry, authorizer


class _SyncExecutor:
    def execute(self, call: ToolCall) -> ToolOutcome:
        return ToolOutcome.ok("done")


class _AsyncExecutor:
    async def execute(self, call: ToolCall) -> ToolOutcome:
        return ToolOutcome.ok("done")


def test_protocols_are_structural() -> None:
    assert isinstance(_Authorizer(True), ToolAuthorizer)
    assert not isinstance(object(), ToolAuthorizer)
    assert isinstance(_SyncExecutor(), ToolExecutor)
    assert isinstance(_AsyncExecutor(), AsyncToolExecutor)


def test_registry_permits_when_scope_and_authorizer_agree() -> None:
    registry, authorizer = _registry(allowed=True)
    scopes = frozenset({"cms.articles:read"})
    assert registry.permits("outline", subject="alice", scopes=scopes)
    assert authorizer.calls == [("alice", scopes)]


def test_registry_refuses_without_the_required_scope() -> None:
    registry, authorizer = _registry(allowed=True)
    assert not registry.permits("outline", subject="alice", scopes=frozenset())
    assert authorizer.calls == []


def test_registry_honours_an_authorizer_refusal() -> None:
    registry, _ = _registry(allowed=False)
    scopes = frozenset({"cms.articles:read"})
    assert not registry.permits("outline", subject="alice", scopes=scopes)


def test_registry_refuses_an_unknown_tool() -> None:
    registry, authorizer = _registry(allowed=True)
    assert not registry.permits("missing", subject="alice", scopes=frozenset())
    assert authorizer.calls == []


def test_registry_rejects_a_mismatched_key() -> None:
    with pytest.raises(ValidationError):
        ToolRegistry(specs={"other": sample_tool_spec()}, authorizer=_Authorizer(True))


def test_registry_rejects_a_non_authorizer() -> None:
    with pytest.raises(ValidationError):
        ToolRegistry(specs={}, authorizer=object())  # type: ignore[arg-type]
