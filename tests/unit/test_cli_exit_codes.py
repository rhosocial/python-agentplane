# tests/unit/test_cli_exit_codes.py
"""The CLI's exit code comes from the refusal's class or family, and `--json` agrees.

The shape being pinned: an application's own code (``plan_hash_mismatch``) must
not exit ``1``, because ``1`` is what a script reads as "the program broke". An
unknown code lands in the family its error class declares; a rate limit is
placed by *class* before any code is read, so an app's own over-quota code still
exits ``6``; the numbers this shell has already published keep their value; and
the JSON error object names the same code and family the exit code was derived
from, so a script can branch on either.
"""

from __future__ import annotations

import io
import json

import pytest

from rhosocial.agentplane import (
    ActionSpec,
    AgentplaneError,
    Application,
    AsyncApplication,
    AsyncMountedAction,
    CliBinding,
    DuplicateObject,
    ErrorFamily,
    MountedAction,
    NotFound,
    PermissionDenied,
    RateLimited,
    ServiceUnavailable,
    StateConflict,
    Unauthenticated,
    ValidationError,
)
from rhosocial.agentplane.action.async_ import AsyncAction
from rhosocial.agentplane.action.sync import Action
from rhosocial.agentplane.core.container.async_ import AsyncContainer
from rhosocial.agentplane.shell.cli.async_ import AsyncCliShell
from rhosocial.agentplane.shell.cli.common import CLASS_EXITS, EXIT_CODES, FAMILY_EXITS, exit_code
from rhosocial.agentplane.shell.cli.sync import CliShell
from rhosocial.agentplane.surfaces.async_ import abare_surface
from rhosocial.agentplane.surfaces.sync import Surface


class PlanHashMismatch(StateConflict):
    """An app-defined code on a family the framework already understands."""

    code = "plan_hash_mismatch"


class PlanUnrecognisedError(AgentplaneError):
    """An app-defined code that declares no family at all."""

    code = "plan_unrecognised"


class QuotaExceeded(RateLimited):
    """A downstream app's own over-quota code, on the framework's rate-limit class.

    This is the case the class-level rule exists for: the code string is the
    application's, but "too many requests, back off" is still what happened.
    """

    code = "quota_exceeded"


class MisnamedRateLimit(RateLimited):
    """A rate-limit class carrying a published code that maps elsewhere.

    It exists to pin the precedence: the class decides before the exact-code
    override is even consulted.
    """

    code = "service_unavailable"


class CapacityExhausted(ServiceUnavailable):
    """The mirror case: an app's own code on an unavailable class that is not a limit."""

    code = "capacity_exhausted"


def _sync_shell(exc: Exception) -> tuple[CliShell, io.StringIO, io.StringIO]:
    class _Refuse(Action):
        def run(self, ctx):
            raise exc

    spec = ActionSpec(
        id="refuse",
        action=_Refuse(),
        track="sync",
        credential="none",
        surfaces=frozenset({"cli"}),
        cli=CliBinding(command=("refuse",)),
    )
    application = Application(
        title="cli",
        settings=None,
        container=object(),
        actions=(MountedAction(spec=spec, surface="command"),),
        surfaces={"command": Surface("command")},
    )
    out, err = io.StringIO(), io.StringIO()
    shell = CliShell(prog="test", out=out, err=err)
    application.mount_cli(shell)
    return shell, out, err


def _async_shell(exc: Exception) -> tuple[AsyncCliShell, io.StringIO, io.StringIO]:
    class _Refuse(AsyncAction):
        async def run(self, ctx):
            raise exc

    spec = ActionSpec(
        id="refuse",
        action=_Refuse(),
        track="async",
        credential="none",
        surfaces=frozenset({"cli"}),
        cli=CliBinding(command=("refuse",)),
    )
    application = AsyncApplication(
        title="cli",
        settings=None,
        container=AsyncContainer(),
        actions=(AsyncMountedAction(spec=spec, surface="command"),),
        surfaces={"command": abare_surface("command")},
    )
    out, err = io.StringIO(), io.StringIO()
    shell = AsyncCliShell(prog="test", out=out, err=err)
    application.mount_cli(shell)
    return shell, out, err


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        # Published exact-code numbers, unchanged.
        (ValidationError("bad"), 2),
        (Unauthenticated("no token"), 3),
        (PermissionDenied("no scope"), 3),
        (NotFound("gone"), 4),
        (DuplicateObject("again"), 5),
        (StateConflict("changed"), 5),
        (RateLimited("slow down"), 6),
        (ServiceUnavailable("down"), 7),
        # An app-defined code follows its class's family instead of falling to 1.
        (PlanHashMismatch("changed"), 5),
        # A rate limit is placed by class, whatever code the app gave it.
        (QuotaExceeded("over quota"), 6),
        # The class rule is checked before an exact-code override: an app cannot
        # turn its rate limit into a "down" answer by borrowing that code.
        (MisnamedRateLimit("slow down"), 6),
        # The mirror case: a non-rate unavailable still exits the family's 7.
        (CapacityExhausted("no capacity"), 7),
        # A code nothing knows and no family to place it: the crash number.
        (PlanUnrecognisedError("unknown"), 1),
    ],
)
def test_the_exit_code_comes_from_the_class_or_the_family(
    exc: AgentplaneError, expected: int
) -> None:
    assert exit_code(exc) == expected


def test_the_class_rule_wins_over_the_exact_code_override() -> None:
    """Precedence, spelled out: class first, then the published code, then family."""
    assert EXIT_CODES["service_unavailable"] == 7
    assert exit_code(MisnamedRateLimit("slow down")) == 6
    assert exit_code(ServiceUnavailable("down")) == 7


def test_an_app_cannot_lose_retry_semantics_by_naming_its_own_code() -> None:
    """Subclassing the rate-limit class is all an app has to do; the code is its own."""
    assert QuotaExceeded.code == "quota_exceeded"
    assert exit_code(QuotaExceeded("over quota")) == EXIT_CODES["rate_limited"] == 6


def test_a_class_rule_refines_a_family_rather_than_replacing_it() -> None:
    """Each class entry splits its family's single number into two answers."""
    for kind, number in CLASS_EXITS:
        exc = kind("x")
        assert ErrorFamily.of(exc) is ErrorFamily.UNAVAILABLE
        assert number != FAMILY_EXITS[ErrorFamily.UNAVAILABLE]


def test_every_family_has_a_number_and_none_is_the_crash_number_by_accident() -> None:
    assert set(FAMILY_EXITS) == set(ErrorFamily)
    assert EXIT_CODES["internal_error"] == FAMILY_EXITS[ErrorFamily.INTERNAL]
    # Only the internal family may answer 1: that number means "it broke".
    assert [family for family, number in FAMILY_EXITS.items() if number == 1] == [
        ErrorFamily.INTERNAL
    ]


def test_an_app_defined_code_exits_as_the_refusal_it_is() -> None:
    shell, _, err = _sync_shell(PlanHashMismatch("the plan changed"))

    assert shell.execute(["refuse", "--json"]) == 5
    payload = json.loads(err.getvalue())["error"]
    assert payload["code"] == "plan_hash_mismatch"
    assert payload["family"] == "conflict"
    assert payload["message"] == "the plan changed"


def test_json_carries_the_same_code_and_family_the_exit_code_used() -> None:
    shell, _, err = _sync_shell(
        ValidationError("count must be positive", details={"field": "count"})
    )

    code = shell.execute(["refuse", "--json"])
    payload = json.loads(err.getvalue())["error"]

    assert code == 2
    assert payload == {
        "code": "validation_error",
        "family": "validation",
        "message": "count must be positive",
        "details": {"field": "count"},
    }


def test_json_names_the_app_rate_limit_the_exit_code_used() -> None:
    """The ``--json`` body agrees with the number: its own code, the unavailable
    family (the class decides it), and the retry hint beside ``details``."""
    shell, _, err = _sync_shell(QuotaExceeded("over quota", details={"limit": 3}, retry_after=30.0))

    assert shell.execute(["refuse", "--json"]) == 6
    assert json.loads(err.getvalue())["error"] == {
        "code": "quota_exceeded",
        "family": "unavailable",
        "message": "over quota",
        "details": {"limit": 3},
        "retry_after": 30.0,
    }


def test_the_async_track_exits_6_for_an_app_rate_limit_too() -> None:
    sync_shell, _, sync_err = _sync_shell(QuotaExceeded("over quota"))
    async_shell, _, async_err = _async_shell(QuotaExceeded("over quota"))

    sync_code = sync_shell.execute(["refuse", "--json"])
    async_code = async_shell.execute(["refuse", "--json"])

    assert (sync_code, async_code) == (6, 6)
    assert json.loads(sync_err.getvalue()) == json.loads(async_err.getvalue())


def test_the_family_is_derived_once_for_both_halves() -> None:
    """Whatever the exit code used is what the JSON names — no second opinion."""
    exc = PlanHashMismatch("changed")
    assert FAMILY_EXITS[exc.family] == exit_code(exc)


def test_human_mode_stays_one_sentence() -> None:
    shell, out, err = _sync_shell(NotFound("no such plan"))

    assert shell.execute(["refuse"]) == 4
    assert out.getvalue() == ""
    assert err.getvalue() == "not_found: no such plan\n"


def test_details_are_bounded_on_the_cli_path_too() -> None:
    """The bounding walk lives in the refusal, so no shell has to remember it."""
    shell, _, err = _sync_shell(
        StateConflict("changed", details={"handle": object(), "plan_hash": "abc"})
    )

    shell.execute(["refuse", "--json"])

    assert json.loads(err.getvalue())["error"]["details"] == {"plan_hash": "abc"}


def test_the_async_track_cli_answers_exactly_like_the_sync_one() -> None:
    """Peers: same family, same number, same JSON, one written contract."""
    sync_shell, _, sync_err = _sync_shell(PlanHashMismatch("changed", details={"plan": "p1"}))
    async_shell, _, async_err = _async_shell(PlanHashMismatch("changed", details={"plan": "p1"}))

    sync_code = sync_shell.execute(["refuse", "--json"])
    async_code = async_shell.execute(["refuse", "--json"])

    assert (sync_code, async_code) == (5, 5)
    assert json.loads(sync_err.getvalue()) == json.loads(async_err.getvalue())
