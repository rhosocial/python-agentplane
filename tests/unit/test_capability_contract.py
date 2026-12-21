# tests/unit/test_capability_contract.py
"""Mechanized proofs of the capability contract (C5, C6, C7, C8).

The framework models surfaces (``SurfaceManifest`` / ``ActionSurfaces``) but
not identity, providers or platform availability, so those are small typed
fakes here: a profile is (identity capability set, provider triples, platform
surfaces) and a capability declares what it requires.  C6 is checked against
the real manifest of a real ``AsyncApplication``; the rest are properties of
the local policy objects.  No database and no network.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from itertools import product
from typing import Any, Literal

import pytest

from rhosocial.agentplane import (
    ActionSpec,
    AsyncApplication,
    AsyncMountedAction,
    CliBinding,
    McpBinding,
    RestBinding,
    SurfaceManifest,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.surfaces.async_ import abare_surface

# --- the profile model -------------------------------------------------------

RequirementKind = Literal["identity", "provider", "surface"]
WhenAbsent = Literal["refuse", "degrade"]


@dataclass(frozen=True, order=True)
class Requirement:
    """One thing a profile must offer before a capability is available."""

    kind: RequirementKind
    name: str


@dataclass(frozen=True, order=True)
class Provider:
    """A provider as a triple: what it is, how it is reached, its major version."""

    name: str
    transport: str = "in-process"
    version: int = 1


@dataclass(frozen=True)
class Profile:
    """What a deployment offers: identities, provider triples, platform surfaces."""

    identity: frozenset[str] = frozenset({"anonymous"})
    providers: frozenset[Provider] = frozenset()
    surfaces: frozenset[str] = frozenset()

    @classmethod
    def empty(cls) -> Profile:
        """No providers, no platform surfaces -- identity is still selected."""
        return cls()

    def satisfies(self, requirement: Requirement) -> bool:
        if requirement.kind == "identity":
            if requirement.name == "selected":
                return bool(self.identity)
            return requirement.name in self.identity
        if requirement.kind == "provider":
            return any(provider.name == requirement.name for provider in self.providers)
        return requirement.name in self.surfaces

    def satisfies_all(self, requirements: Iterable[Requirement]) -> bool:
        return all(self.satisfies(requirement) for requirement in requirements)

    @property
    def label(self) -> str:
        identities = ",".join(sorted(self.identity)) or "-"
        providers = ",".join(sorted(provider.name for provider in self.providers)) or "-"
        surfaces = ",".join(sorted(self.surfaces)) or "-"
        return f"identity={identities};providers={providers};surfaces={surfaces}"


@dataclass(frozen=True)
class Capability:
    """A named capability, what it requires, and what to do when absent."""

    name: str
    requires: frozenset[Requirement] = frozenset()
    intrinsic: bool = False
    when_absent: WhenAbsent = "refuse"
    fallback: str | None = None

    def __post_init__(self) -> None:
        if self.intrinsic and any(item.kind != "identity" for item in self.requires):
            raise ValueError("an intrinsic capability cannot require providers or surfaces")
        if self.when_absent == "degrade" and not self.fallback:
            raise ValueError("a degrading capability needs a fallback")

    def available(self, profile: Profile) -> bool:
        if self.intrinsic:
            # Intrinsic work needs a selected identity, never a provider.
            return bool(profile.identity)
        return profile.satisfies_all(self.requires)


def _profiles() -> tuple[Profile, ...]:
    identities: tuple[frozenset[str], ...] = (
        frozenset(),
        frozenset({"anonymous"}),
        frozenset({"user"}),
        frozenset({"user", "admin"}),
        frozenset({"service"}),
    )
    providers: tuple[frozenset[Provider], ...] = (
        frozenset(),
        frozenset({Provider("http")}),
        frozenset({Provider("http"), Provider("mcp")}),
        frozenset({Provider("mcp", "remote", 2)}),
    )
    surfaces: tuple[frozenset[str], ...] = (
        frozenset(),
        frozenset({"rest"}),
        frozenset({"rest", "cli"}),
        frozenset({"rest", "cli", "mcp", "web"}),
    )
    return tuple(
        Profile(identity=identity, providers=provider_set, surfaces=surface_set)
        for identity, provider_set, surface_set in product(identities, providers, surfaces)
    )


def _capabilities() -> tuple[Capability, ...]:
    return (
        Capability(
            "session",
            requires=frozenset({Requirement("identity", "selected")}),
            intrinsic=True,
        ),
        Capability("audit.read", requires=frozenset({Requirement("identity", "admin")})),
        Capability(
            "runs.read",
            requires=frozenset(
                {Requirement("identity", "selected"), Requirement("provider", "github")}
            ),
        ),
        Capability(
            "runs.stream",
            requires=frozenset({Requirement("provider", "github"), Requirement("surface", "mcp")}),
        ),
        Capability("page.render", requires=frozenset({Requirement("surface", "web")})),
        Capability("cli.run", requires=frozenset({Requirement("surface", "cli")})),
        Capability(
            "audit.write",
            requires=frozenset(
                {Requirement("identity", "admin"), Requirement("provider", "github")}
            ),
            when_absent="degrade",
            fallback="audit.pending",
        ),
    )


# --- C5 ----------------------------------------------------------------------


@pytest.mark.parametrize("profile", _profiles(), ids=lambda profile: profile.label)
def test_c5_available_implies_requirements_are_satisfied(profile: Profile) -> None:
    for capability in _capabilities():
        if capability.available(profile):
            assert profile.satisfies_all(capability.requires), capability.name


def test_c5_an_intrinsic_capability_cannot_require_a_provider() -> None:
    with pytest.raises(ValueError):
        Capability(
            "bad",
            requires=frozenset({Requirement("provider", "github")}),
            intrinsic=True,
        )


# --- C6: manifest truth ------------------------------------------------------

#: What each surface needs from a profile to be served at all.
SURFACE_REQUIRES: dict[str, frozenset[Requirement]] = {
    "rest": frozenset({Requirement("surface", "rest"), Requirement("provider", "http")}),
    "cli": frozenset({Requirement("surface", "cli")}),
    "mcp": frozenset({Requirement("surface", "mcp"), Requirement("provider", "mcp")}),
    "web": frozenset({Requirement("surface", "web"), Requirement("provider", "http")}),
}


class _Echo(AsyncAction):
    async def run(self, ctx: Any) -> dict[str, Any]:
        return {"ok": True}


def _application() -> AsyncApplication:
    specs = (
        ActionSpec(
            id="echo.rest",
            action=_Echo(),
            track="async",
            credential="none",
            rest=RestBinding(path="/echo", method="POST"),
        ),
        ActionSpec(
            id="echo.mcp",
            action=_Echo(),
            track="async",
            credential="none",
            mcp=McpBinding(tool="echo_mcp"),
        ),
        ActionSpec(
            id="echo.both",
            action=_Echo(),
            track="async",
            credential="none",
            rest=RestBinding(path="/both", method="POST"),
            mcp=McpBinding(tool="echo_both"),
            cli=CliBinding(command=("echo", "both")),
        ),
    )
    return AsyncApplication(
        title="capabilities",
        settings=None,
        container=AsyncContainer(),
        actions=tuple(AsyncMountedAction(spec=spec, surface="api") for spec in specs),
        surfaces={"api": abare_surface("api")},
    )


def _implemented(manifest: SurfaceManifest) -> frozenset[str]:
    return frozenset(
        binding.channel
        for contract in manifest.actions
        for binding in contract.bindings
        if not binding.stub
    )


def _declared(manifest: SurfaceManifest, profile: Profile) -> frozenset[str]:
    """What the manifest publishes for this profile (its bound entries)."""
    return frozenset(
        binding.channel
        for contract in manifest.actions
        for binding in contract.bindings
        if not binding.stub and profile.satisfies_all(SURFACE_REQUIRES[binding.channel])
    )


def _available(profile: Profile) -> frozenset[str]:
    """The surfaces the policy says this profile can serve, from a fixed table."""
    return frozenset(
        channel
        for channel, requires in SURFACE_REQUIRES.items()
        if Capability(channel, requires=requires).available(profile)
    )


def test_c6_the_manifest_declares_exactly_what_is_implemented_and_available() -> None:
    manifest = _application().surface_manifest()
    implemented = _implemented(manifest)

    # The fixture must exercise both bound and unsupported entries, or the
    # property would be vacuously true.
    assert implemented == {"rest", "mcp", "cli"}
    assert any(binding.stub for contract in manifest.actions for binding in contract.bindings)

    for profile in _profiles():
        assert _declared(manifest, profile) == implemented & _available(profile)


# --- C7 ----------------------------------------------------------------------


def test_c7_intrinsic_capabilities_survive_the_empty_profile() -> None:
    profile = Profile.empty()

    assert profile.providers == frozenset()
    assert profile.surfaces == frozenset()
    assert profile.identity  # identity is still selected

    for capability in _capabilities():
        if capability.intrinsic:
            assert capability.available(profile)
    assert not Capability(
        "runs.read", requires=frozenset({Requirement("provider", "github")})
    ).available(profile)


# --- C8: degradation keeps the data -----------------------------------------


class CapabilityRefusedError(RuntimeError):
    """The policy says no and has no fallback."""


@dataclass(frozen=True)
class WriteOutcome:
    value: Any
    derived: str
    pending: bool = False


class PolicyObject:
    """A generic write path: no database, only the policy decision."""

    def __init__(self, capability: Capability, derive: Callable[[Any], str]) -> None:
        self._capability = capability
        self._derive = derive

    def write(self, value: Any, profile: Profile) -> WriteOutcome:
        if self._capability.available(profile):
            return WriteOutcome(value=value, derived=self._derive(value))
        if self._capability.when_absent == "degrade":
            # The value is kept as written; only the derivation is postponed.
            return WriteOutcome(
                value=value,
                derived=str(self._capability.fallback),
                pending=True,
            )
        raise CapabilityRefusedError(self._capability.name)

    def replay(self, outcome: WriteOutcome, profile: Profile) -> WriteOutcome:
        if not outcome.pending or not self._capability.available(profile):
            return outcome
        return WriteOutcome(value=outcome.value, derived=self._derive(outcome.value))


def _degrading_policy() -> PolicyObject:
    capability = Capability(
        "audit.write",
        requires=frozenset({Requirement("provider", "github")}),
        when_absent="degrade",
        fallback="audit.pending",
    )
    return PolicyObject(capability, derive=lambda value: f"audit:{value['id']}")


def test_c8_a_degraded_write_succeeds_and_is_pending() -> None:
    written = _degrading_policy().write({"id": 7}, Profile.empty())

    assert written.value == {"id": 7}
    assert written.derived == "audit.pending"
    assert written.pending


def test_c8_a_pending_result_can_be_replayed_without_losing_data() -> None:
    policy = _degrading_policy()
    written = policy.write({"id": 7}, Profile.empty())

    still_absent = policy.replay(written, Profile.empty())
    assert still_absent == written

    resolved = policy.replay(written, Profile(providers=frozenset({Provider("github")})))
    assert resolved == WriteOutcome(value={"id": 7}, derived="audit:7")


def test_c8_a_refused_capability_is_loud_not_lossy() -> None:
    capability = Capability(
        "audit.write",
        requires=frozenset({Requirement("provider", "github")}),
    )

    with pytest.raises(CapabilityRefusedError):
        PolicyObject(capability, derive=str).write("x", Profile.empty())


def test_c8_a_degrading_capability_must_declare_a_fallback() -> None:
    with pytest.raises(ValueError):
        Capability("audit.write", when_absent="degrade")
