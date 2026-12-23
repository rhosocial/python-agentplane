# tests/unit/test_assist_tool_provider.py
"""The tool provider protocol, its set, its adapters and the in-memory double.

No network, no database: providers are exercised through the in-memory double
and small recording fakes, including the conflict rule, routing, the typed
error outcomes and the fact that authorisation stays in the registry.
"""

from __future__ import annotations

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    AsyncInMemoryToolProvider,
    AsyncRegistryToolProvider,
    AsyncToolProvider,
    AsyncToolProviderSet,
    DuplicateToolError,
    InMemoryToolProvider,
    ProviderToolRegistry,
    RegistryToolProvider,
    ScriptExhaustedError,
    ToolCall,
    ToolOutcome,
    ToolProvider,
    ToolProviderIndex,
    ToolProviderSet,
    ToolRegistry,
    ToolScript,
    ToolSpec,
    ToolState,
    UnknownToolError,
)


def spec(name: str, scope: str | None = None) -> ToolSpec:
    return ToolSpec(
        name=name,
        description=f"The {name} tool",
        schema={"type": "object", "properties": {}},
        required_scope=scope,
    )


def call(name: str, call_id: str = "c-1") -> ToolCall:
    return ToolCall(call_id=call_id, name=name, arguments={})


class RecordingAuthorizer:
    """Records the decisions asked of it and answers a fixed way."""

    def __init__(self, allowed: bool = True) -> None:
        self.allowed = allowed
        self.calls: list[tuple[str, frozenset[str]]] = []

    def permits(self, spec: ToolSpec, *, subject: str, scopes: frozenset[str]) -> bool:
        self.calls.append((subject, scopes))
        return self.allowed


class RecordingExecutor:
    """Records calls and answers with one fixed outcome."""

    def __init__(self, outcome: ToolOutcome | None = None) -> None:
        self.outcome = outcome or ToolOutcome.ok("ran")
        self.calls: list[ToolCall] = []

    def execute(self, call: ToolCall) -> ToolOutcome:
        self.calls.append(call)
        return self.outcome


class AsyncRecordingExecutor:
    """The asynchronous track of :class:`RecordingExecutor`."""

    def __init__(self, outcome: ToolOutcome | None = None) -> None:
        self.outcome = outcome or ToolOutcome.ok("ran")
        self.calls: list[ToolCall] = []

    async def execute(self, call: ToolCall) -> ToolOutcome:
        self.calls.append(call)
        return self.outcome


class BadProvider:
    """Declares one tool and answers with something that is not an outcome."""

    def specs(self) -> tuple[ToolSpec, ...]:
        return (spec("bad"),)

    def execute(self, call: ToolCall) -> ToolOutcome:
        return "not an outcome"  # type: ignore[return-value]


class TwiceProvider:
    """Declares the same name twice, as a buggy plugin would."""

    def specs(self) -> tuple[ToolSpec, ...]:
        return (spec("alpha"), spec("alpha"))

    def execute(self, call: ToolCall) -> ToolOutcome:
        return ToolOutcome.ok()


def test_the_protocols_are_structural() -> None:
    assert isinstance(InMemoryToolProvider([spec("alpha")]), ToolProvider)
    assert isinstance(AsyncInMemoryToolProvider([spec("alpha")]), AsyncToolProvider)
    assert isinstance(ToolProviderSet([]), ToolProvider)
    assert isinstance(AsyncToolProviderSet([]), AsyncToolProvider)
    assert not isinstance(object(), ToolProvider)


def test_the_sets_are_provider_indexes() -> None:
    assert isinstance(ToolProviderSet([]), ToolProviderIndex)
    assert isinstance(AsyncToolProviderSet([]), ToolProviderIndex)


def test_specs_merge_in_registration_order() -> None:
    first = InMemoryToolProvider([spec("alpha"), spec("beta")])
    second = InMemoryToolProvider([spec("gamma")])
    providers = ToolProviderSet([first, second])
    assert providers.providers == (first, second)
    assert [declaration.name for declaration in providers.specs()] == [
        "alpha",
        "beta",
        "gamma",
    ]


def test_a_duplicate_declaration_is_refused() -> None:
    first = InMemoryToolProvider([spec("alpha")])
    second = InMemoryToolProvider([spec("alpha")])
    with pytest.raises(DuplicateToolError) as caught:
        ToolProviderSet([first, second])
    assert caught.value.tool == "alpha"
    assert caught.value.first_provider == 0
    assert caught.value.second_provider == 1
    assert caught.value.code == "duplicate_tool"


def test_a_duplicate_inside_one_provider_is_refused() -> None:
    with pytest.raises(DuplicateToolError) as caught:
        ToolProviderSet([TwiceProvider()])
    assert caught.value.first_provider == 0
    assert caught.value.second_provider == 0


def test_provider_for_routes_to_the_declaring_provider() -> None:
    first = InMemoryToolProvider([spec("alpha")])
    second = InMemoryToolProvider([spec("beta")])
    providers = ToolProviderSet([first, second])
    assert providers.provider_for("alpha") is first
    assert providers.provider_for("beta") is second


def test_an_unknown_tool_is_a_typed_routing_error() -> None:
    providers = ToolProviderSet([InMemoryToolProvider([spec("alpha")])])
    with pytest.raises(UnknownToolError) as caught:
        providers.provider_for("missing")
    assert caught.value.tool == "missing"
    assert caught.value.code == "tool_not_found"
    with pytest.raises(UnknownToolError):
        providers.execute(call("missing"))


def test_execute_routes_only_to_the_owner() -> None:
    first = InMemoryToolProvider([spec("alpha")], [ToolOutcome.ok("alpha ran")])
    second = InMemoryToolProvider([spec("beta")], [ToolOutcome.ok("beta ran")])
    providers = ToolProviderSet([first, second])

    assert providers.execute(call("beta", "c-2")) == ToolOutcome.ok("beta ran")
    assert second.calls == (call("beta", "c-2"),)
    assert first.calls == ()


def test_a_provider_failure_is_a_typed_error_outcome() -> None:
    exploding = InMemoryToolProvider([spec("alpha")], [RuntimeError("database gone")])
    outcome = ToolProviderSet([exploding]).execute(call("alpha"))
    assert outcome.state is ToolState.ERROR
    assert not outcome.succeeded
    assert "RuntimeError" in (outcome.error or "")
    assert "database gone" in (outcome.error or "")


def test_a_provider_failure_is_bounded() -> None:
    exploding = InMemoryToolProvider([spec("alpha")], [RuntimeError("x" * 5000)])
    outcome = ToolProviderSet([exploding]).execute(call("alpha"))
    assert outcome.state is ToolState.ERROR
    assert len(outcome.error or "") <= 300
    assert "\n" not in (outcome.error or "")


def test_a_foreign_provider_answer_is_a_typed_error_outcome() -> None:
    outcome = ToolProviderSet([BadProvider()]).execute(call("bad"))
    assert outcome.state is ToolState.ERROR
    assert "str" in (outcome.error or "")


def test_a_set_refuses_a_provider_of_the_other_track() -> None:
    with pytest.raises(ValidationError):
        ToolProviderSet([AsyncInMemoryToolProvider([spec("alpha")])])
    with pytest.raises(ValidationError):
        AsyncToolProviderSet([InMemoryToolProvider([spec("alpha")])])


def test_a_set_refuses_a_non_provider() -> None:
    with pytest.raises(ValidationError):
        ToolProviderSet([object()])  # type: ignore[list-item]


def test_registry_tool_provider_declares_and_executes() -> None:
    registry = ToolRegistry(
        specs={"alpha": spec("alpha")},
        authorizer=RecordingAuthorizer(),
    )
    executor = RecordingExecutor()
    provider = RegistryToolProvider(registry, executor)

    assert isinstance(provider, ToolProvider)
    assert provider.specs() == (spec("alpha"),)
    assert provider.execute(call("alpha")) == executor.outcome
    assert executor.calls == [call("alpha")]


def test_registry_tool_provider_refuses_an_undeclared_tool() -> None:
    registry = ToolRegistry(specs={"alpha": spec("alpha")}, authorizer=RecordingAuthorizer())
    executor = RecordingExecutor()
    with pytest.raises(UnknownToolError):
        RegistryToolProvider(registry, executor).execute(call("missing"))
    assert executor.calls == []


def test_registry_tool_provider_does_not_authorise() -> None:
    authorizer = RecordingAuthorizer(allowed=False)
    registry = ToolRegistry(
        specs={"alpha": spec("alpha", "scope:read")},
        authorizer=authorizer,
    )
    outcome = RegistryToolProvider(registry, RecordingExecutor()).execute(call("alpha"))
    assert outcome.succeeded
    assert authorizer.calls == []


def test_registry_providers_refuse_the_other_track_executor() -> None:
    registry = ToolRegistry(specs={}, authorizer=RecordingAuthorizer())
    with pytest.raises(ValidationError):
        RegistryToolProvider(registry, AsyncRecordingExecutor())
    with pytest.raises(ValidationError):
        AsyncRegistryToolProvider(registry, RecordingExecutor())


def test_provider_tool_registry_projects_the_specs() -> None:
    providers = ToolProviderSet([InMemoryToolProvider([spec("alpha", "scope:read")])])
    projection = ProviderToolRegistry(providers)

    assert list(projection.specs()) == ["alpha"]
    registry = projection.registry(RecordingAuthorizer())
    assert isinstance(registry, ToolRegistry)
    assert registry.spec("alpha") == spec("alpha", "scope:read")


def test_authorisation_stays_in_the_registry() -> None:
    authorizer = RecordingAuthorizer(allowed=True)
    providers = ToolProviderSet([InMemoryToolProvider([spec("alpha", "scope:read")])])
    registry = ProviderToolRegistry(providers).registry(authorizer)
    granted = frozenset({"scope:read"})

    assert registry.permits("alpha", subject="alice", scopes=granted)
    assert authorizer.calls == [("alice", granted)]
    assert not registry.permits("alpha", subject="alice", scopes=frozenset())
    assert authorizer.calls == [("alice", granted)]
    assert not registry.permits("missing", subject="alice", scopes=granted)


def test_provider_tool_registry_refuses_a_foreign_object() -> None:
    with pytest.raises(ValidationError):
        ProviderToolRegistry(object())  # type: ignore[arg-type]


def test_in_memory_provider_scripts_and_records() -> None:
    provider = InMemoryToolProvider(
        [spec("alpha")],
        [ToolOutcome.ok("first"), RuntimeError("second")],
    )
    assert provider.remaining == 2
    assert provider.execute(call("alpha", "c-1")) == ToolOutcome.ok("first")
    with pytest.raises(RuntimeError):
        provider.execute(call("alpha", "c-2"))
    assert provider.calls == (call("alpha", "c-1"), call("alpha", "c-2"))
    assert provider.remaining == 0


def test_in_memory_provider_reports_an_exhausted_script() -> None:
    provider = InMemoryToolProvider([spec("alpha")])
    with pytest.raises(ScriptExhaustedError):
        provider.execute(call("alpha"))
    assert provider.calls == (call("alpha"),)


def test_in_memory_provider_refuses_an_undeclared_tool() -> None:
    provider = InMemoryToolProvider([spec("alpha")], [ToolOutcome.ok()])
    with pytest.raises(UnknownToolError):
        provider.execute(call("beta"))
    assert provider.calls == ()


def test_in_memory_provider_validates_its_specs() -> None:
    with pytest.raises(ValidationError):
        InMemoryToolProvider([spec("alpha"), spec("alpha")])
    with pytest.raises(ValidationError):
        InMemoryToolProvider([{"name": "alpha"}])  # type: ignore[list-item]


def test_a_tool_script_can_be_shared_between_providers() -> None:
    script = ToolScript([ToolOutcome.ok("a"), ToolOutcome.ok("b")])
    first = InMemoryToolProvider([spec("alpha")], script)
    second = InMemoryToolProvider([spec("beta")], script)

    first.execute(call("alpha"))
    second.execute(call("beta"))

    assert len(script.calls) == 2
    assert script.remaining == 0


async def test_the_async_set_routes_and_executes() -> None:
    first = AsyncInMemoryToolProvider([spec("alpha")], [ToolOutcome.ok("a")])
    second = AsyncInMemoryToolProvider([spec("beta")], [ToolOutcome.ok("b")])
    providers = AsyncToolProviderSet([first, second])

    outcome = await providers.execute(call("beta", "c-2"))
    assert outcome == ToolOutcome.ok("b")
    assert second.calls == (call("beta", "c-2"),)
    assert first.calls == ()


async def test_an_async_provider_failure_is_a_typed_error_outcome() -> None:
    exploding = AsyncInMemoryToolProvider([spec("alpha")], [RuntimeError("gone")])
    outcome = await AsyncToolProviderSet([exploding]).execute(call("alpha"))
    assert outcome.state is ToolState.ERROR
    assert "RuntimeError" in (outcome.error or "")


async def test_async_registry_tool_provider_declares_and_executes() -> None:
    registry = ToolRegistry(specs={"alpha": spec("alpha")}, authorizer=RecordingAuthorizer())
    executor = AsyncRecordingExecutor()
    provider = AsyncRegistryToolProvider(registry, executor)

    assert isinstance(provider, AsyncToolProvider)
    assert provider.specs() == (spec("alpha"),)
    assert await provider.execute(call("alpha")) == executor.outcome
    assert executor.calls == [call("alpha")]


async def test_async_registry_tool_provider_refuses_an_undeclared_tool() -> None:
    registry = ToolRegistry(specs={"alpha": spec("alpha")}, authorizer=RecordingAuthorizer())
    executor = AsyncRecordingExecutor()
    with pytest.raises(UnknownToolError):
        await AsyncRegistryToolProvider(registry, executor).execute(call("missing"))
    assert executor.calls == []
