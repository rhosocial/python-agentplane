# src/rhosocial/agentplane/assist/tool_provider.py

"""Domain tool providers: the plugin protocol, its set and its adapters.

A provider is an application plugin: it declares the tools it owns and
executes calls for exactly those tools. It never decides who may call -- no
subject or scope reaches it; ``ToolRegistry`` keeps the ``ToolAuthorizer``
and is the only object that permits a call.

``ToolProviderIndex`` holds the track-neutral half (ordered declarations and
name ownership). ``ToolProviderSet`` / ``AsyncToolProviderSet`` add execution
for one track, ``RegistryToolProvider`` / ``AsyncRegistryToolProvider`` adapt
a registry plus an executor into a provider, and ``ProviderToolRegistry``
projects providers back onto a ``ToolRegistry``.

Name conflicts are refused at construction (:class:`DuplicateToolError`): a
name has exactly one owner, and silently preferring an earlier provider would
make the active tool depend on registration order. An undeclared name is a
routing error (:class:`UnknownToolError`); a declared tool whose provider
fails is a typed ``ToolOutcome`` in the ERROR state, never an unhandled
exception.
"""

from __future__ import annotations

import inspect
from collections.abc import Iterable, Mapping
from typing import Generic, Protocol, TypeVar, runtime_checkable

from ..errors import NotFound, ValidationError
from .tools import (
    AsyncToolExecutor,
    ToolAuthorizer,
    ToolCall,
    ToolExecutor,
    ToolOutcome,
    ToolRegistry,
    ToolSpec,
)

#: Provider failure summaries are data: one line, bounded.
MAX_PROVIDER_ERROR_CHARS = 300


class UnknownToolError(NotFound):
    """No provider declared the requested tool name."""

    code = "tool_not_found"

    def __init__(self, name: str) -> None:
        super().__init__(
            f"tool {name!r} is not declared by any provider",
            details={"tool": name},
        )
        self.tool = name


class DuplicateToolError(ValidationError):
    """Two providers declared the same tool name.

    ``first_provider`` and ``second_provider`` are positions in the set's
    registration order, so the report names the two declarations that clash.
    """

    code = "duplicate_tool"

    def __init__(self, name: str, *, first: int, second: int) -> None:
        super().__init__(
            f"tool {name!r} is declared twice (provider positions {first} and {second})",
            details={"tool": name, "first_provider": first, "second_provider": second},
        )
        self.tool = name
        self.first_provider = first
        self.second_provider = second


@runtime_checkable
class ToolDeclarations(Protocol):
    """The track-neutral half of a provider: the tools it declares."""

    def specs(self) -> tuple[ToolSpec, ...]: ...


@runtime_checkable
class ToolProvider(ToolDeclarations, Protocol):
    """A domain tool plugin on the synchronous track.

    ``execute`` answers only calls for tools :meth:`specs` declared, and it
    never decides who may call: no subject or scope reaches it.
    """

    def execute(self, call: ToolCall) -> ToolOutcome: ...


@runtime_checkable
class AsyncToolProvider(ToolDeclarations, Protocol):
    """A domain tool plugin on the asynchronous track; same method names."""

    async def execute(self, call: ToolCall) -> ToolOutcome: ...


#: One provider type of either track.
P = TypeVar("P", bound=ToolDeclarations)


class ToolProviderIndex(Generic[P]):
    """An ordered set of providers with deterministic name ownership.

    Providers keep registration order, and :meth:`specs` returns their
    declarations in that order. A tool name belongs to exactly one provider:
    a later provider declaring an owned name is refused with
    :class:`DuplicateToolError` instead of shadowing it, so which provider
    answers never depends on registration order.
    """

    def __init__(self, providers: Iterable[P]) -> None:
        ordered = tuple(providers)
        owners: dict[str, int] = {}
        specs: list[ToolSpec] = []
        for position, provider in enumerate(ordered):
            if not isinstance(provider, ToolDeclarations):
                raise ValidationError(f"tool providers must declare specs(), got {provider!r}")
            declared = provider.specs()
            if not isinstance(declared, tuple):
                declared = tuple(declared)
            for spec in declared:
                if not isinstance(spec, ToolSpec):
                    raise ValidationError(f"tool provider returned {spec!r}, not a ToolSpec")
                if spec.name in owners:
                    raise DuplicateToolError(spec.name, first=owners[spec.name], second=position)
                owners[spec.name] = position
                specs.append(spec)
        self._providers = ordered
        self._owners = owners
        self._specs = tuple(specs)

    @property
    def providers(self) -> tuple[P, ...]:
        """The providers in registration order."""
        return self._providers

    def specs(self) -> tuple[ToolSpec, ...]:
        """Every declaration, in registration order and with unique names."""
        return self._specs

    def provider_for(self, name: str) -> P:
        """The provider that declared ``name``; raises if none did."""
        position = self._owners.get(name)
        if position is None:
            raise UnknownToolError(name)
        return self._providers[position]

    def checked(self, outcome: object) -> ToolOutcome:
        """``outcome`` if it is a ToolOutcome, else a typed ERROR outcome."""
        if isinstance(outcome, ToolOutcome):
            return outcome
        return ToolOutcome.failed(
            f"tool provider returned {type(outcome).__name__}, not a ToolOutcome"
        )

    @staticmethod
    def failure(error: BaseException) -> ToolOutcome:
        """A bounded one-line ERROR outcome from a provider exception."""
        message = " ".join(str(error).split()) or type(error).__name__
        text = f"tool provider failed: {type(error).__name__}: {message}"
        if len(text) > MAX_PROVIDER_ERROR_CHARS:
            text = text[: MAX_PROVIDER_ERROR_CHARS - 3].rstrip() + "..."
        return ToolOutcome.failed(text)


class ToolProviderSet(ToolProviderIndex[ToolProvider]):
    """The synchronous provider set; it satisfies ``ToolProvider`` itself.

    A provider of the other track is refused at construction instead of
    returning an un-awaited coroutine.
    """

    def __init__(self, providers: Iterable[ToolProvider]) -> None:
        ordered = tuple(providers)
        for provider in ordered:
            if not isinstance(provider, ToolProvider):
                raise ValidationError(
                    f"tool providers must declare specs() and execute(), got {provider!r}"
                )
            if inspect.iscoroutinefunction(provider.execute):
                raise ValidationError("an asynchronous provider belongs to AsyncToolProviderSet")
        super().__init__(ordered)

    def execute(self, call: ToolCall) -> ToolOutcome:
        """Run the call on its owner; a provider failure becomes an ERROR outcome."""
        provider = self.provider_for(call.name)
        try:
            outcome = provider.execute(call)
        except Exception as exc:  # a provider failure is a tool result, not a crash
            return self.failure(exc)
        return self.checked(outcome)


class AsyncToolProviderSet(ToolProviderIndex[AsyncToolProvider]):
    """The asynchronous provider set; it satisfies ``AsyncToolProvider``.

    A provider of the other track is refused at construction instead of
    being awaited as if it were asynchronous.
    """

    def __init__(self, providers: Iterable[AsyncToolProvider]) -> None:
        ordered = tuple(providers)
        for provider in ordered:
            if not isinstance(provider, AsyncToolProvider):
                raise ValidationError(
                    f"tool providers must declare specs() and execute(), got {provider!r}"
                )
            if not inspect.iscoroutinefunction(provider.execute):
                raise ValidationError("a synchronous provider belongs to ToolProviderSet")
        super().__init__(ordered)

    async def execute(self, call: ToolCall) -> ToolOutcome:
        """Run the call on its owner; a provider failure becomes an ERROR outcome."""
        provider = self.provider_for(call.name)
        try:
            outcome = await provider.execute(call)
        except Exception as exc:  # a provider failure is a tool result, not a crash
            return self.failure(exc)
        return self.checked(outcome)


class RegistryToolProvider:
    """A ``ToolRegistry`` plus an executor, presented as a ``ToolProvider``.

    The registry supplies the declarations and the executor runs the call.
    Authorisation is deliberately not applied here: a provider is invoked
    after the registry permitted the call, and neither this adapter nor the
    executor sees the subject or the scopes.
    """

    def __init__(self, registry: ToolRegistry, executor: ToolExecutor) -> None:
        if not isinstance(registry, ToolRegistry):
            raise ValidationError(f"registry tool provider needs a ToolRegistry, got {registry!r}")
        if not isinstance(executor, ToolExecutor):
            raise ValidationError("registry tool provider needs a ToolExecutor")
        if inspect.iscoroutinefunction(executor.execute):
            raise ValidationError("an asynchronous executor belongs to AsyncRegistryToolProvider")
        self.registry = registry
        self.executor = executor

    def specs(self) -> tuple[ToolSpec, ...]:
        """The registry's declarations, in declaration order."""
        return tuple(self.registry.specs.values())

    def execute(self, call: ToolCall) -> ToolOutcome:
        """Run a declared call through the executor; undeclared names raise."""
        if self.registry.spec(call.name) is None:
            raise UnknownToolError(call.name)
        return self.executor.execute(call)


class AsyncRegistryToolProvider:
    """An ``AsyncToolExecutor`` behind a registry; same methods as the sync one."""

    def __init__(self, registry: ToolRegistry, executor: AsyncToolExecutor) -> None:
        if not isinstance(registry, ToolRegistry):
            raise ValidationError(f"registry tool provider needs a ToolRegistry, got {registry!r}")
        if not isinstance(executor, AsyncToolExecutor):
            raise ValidationError("registry tool provider needs an AsyncToolExecutor")
        if not inspect.iscoroutinefunction(executor.execute):
            raise ValidationError("a synchronous executor belongs to RegistryToolProvider")
        self.registry = registry
        self.executor = executor

    def specs(self) -> tuple[ToolSpec, ...]:
        """The registry's declarations, in declaration order."""
        return tuple(self.registry.specs.values())

    async def execute(self, call: ToolCall) -> ToolOutcome:
        """Run a declared call through the executor; undeclared names raise."""
        if self.registry.spec(call.name) is None:
            raise UnknownToolError(call.name)
        return await self.executor.execute(call)


class ProviderToolRegistry:
    """The reverse adapter: a provider index assembled into a ``ToolRegistry``.

    Providers contribute declarations only. The authorizer handed to
    :meth:`registry` remains the sole authority on who may call what, and the
    resulting registry enforces each spec's ``required_scope`` before asking
    it -- a provider never sees a subject or a scope.
    """

    def __init__(self, providers: ToolProviderIndex[ToolDeclarations]) -> None:
        if not isinstance(providers, ToolProviderIndex):
            raise ValidationError(
                f"provider tool registry needs a provider index, got {providers!r}"
            )
        self.providers = providers

    def specs(self) -> Mapping[str, ToolSpec]:
        """The merged declarations keyed by name, as a ToolRegistry expects."""
        return {spec.name: spec for spec in self.providers.specs()}

    def registry(self, authorizer: ToolAuthorizer) -> ToolRegistry:
        """The ToolRegistry view; authorisation stays in the registry."""
        return ToolRegistry(specs=self.specs(), authorizer=authorizer)
