# tests/unit/test_error_families.py
"""The refusal family, and the payload every surface projects it onto.

Two claims are pinned here that no single shell can prove:

* **one classification, four spellings** — a code an application invents lands
  in the family its error class declares, and each shell's number for that
  family agrees with the HTTP status REST already answers;
* **details are declared and bounded** — an error's details reach the wire
  through one bounding walk, so a driver's object, an over-long string or a
  5,000-key mapping cannot ride along, whatever a shell forgets.
"""

from __future__ import annotations

from dataclasses import dataclass

import pytest

from rhosocial.agentplane import (
    AgentplaneError,
    ConfigurationError,
    DuplicateObject,
    ErrorFamily,
    NotFound,
    PayloadTooLarge,
    PermissionDenied,
    PrincipalNotResolved,
    RateLimited,
    ReauthenticationRequired,
    Refusal,
    RequestTimeout,
    ServiceUnavailable,
    StateConflict,
    StorageUnavailable,
    Unauthenticated,
    ValidationError,
)
from rhosocial.agentplane.shell.cli.common import exit_code
from rhosocial.agentplane.shell.rest.errors import status_for

#: What a REST status says about a refusal's family. The two tables are
#: independent (one speaks HTTP, the other speaks the family), so this is what
#: keeps them from drifting apart.
STATUS_FAMILIES: dict[int, ErrorFamily] = {
    401: ErrorFamily.UNAUTHENTICATED,
    403: ErrorFamily.UNAUTHORIZED,
    404: ErrorFamily.NOT_FOUND,
    409: ErrorFamily.CONFLICT,
    422: ErrorFamily.VALIDATION,
    413: ErrorFamily.VALIDATION,
    408: ErrorFamily.UNAVAILABLE,
    429: ErrorFamily.UNAVAILABLE,
    503: ErrorFamily.UNAVAILABLE,
    500: ErrorFamily.INTERNAL,
}


class PlanHashMismatch(StateConflict):
    """An app-defined code, on a family the framework already understands."""

    code = "plan_hash_mismatch"


class PlanUnrecognisedError(AgentplaneError):
    """An app-defined code that declares no family at all."""

    code = "plan_unrecognised"


class QuotaExceeded(RateLimited):
    """A domain app's over-quota refusal on the framework's rate-limit class.

    The downstream case in miniature: the code is the application's, the kind
    of refusal is the framework's.
    """

    code = "quota_exceeded"


class CapacityExhausted(ServiceUnavailable):
    """The mirror case: an app code on a class that is unavailable but not a limit."""

    code = "capacity_exhausted"


def test_a_framework_error_is_placed_by_its_class() -> None:
    assert AgentplaneError("x").family is ErrorFamily.INTERNAL
    assert ValidationError("x").family is ErrorFamily.VALIDATION
    assert ConfigurationError("x").family is ErrorFamily.VALIDATION
    assert Unauthenticated("x").family is ErrorFamily.UNAUTHENTICATED
    assert PermissionDenied("x").family is ErrorFamily.UNAUTHORIZED
    assert ReauthenticationRequired("x").family is ErrorFamily.UNAUTHORIZED
    assert NotFound("x").family is ErrorFamily.NOT_FOUND
    assert DuplicateObject("x").family is ErrorFamily.CONFLICT
    assert StateConflict("x").family is ErrorFamily.CONFLICT
    assert RateLimited("x").family is ErrorFamily.UNAVAILABLE
    assert ServiceUnavailable("x").family is ErrorFamily.UNAVAILABLE
    assert StorageUnavailable("x").family is ErrorFamily.UNAVAILABLE
    assert PayloadTooLarge("x").family is ErrorFamily.VALIDATION
    assert RequestTimeout("x").family is ErrorFamily.UNAVAILABLE


def test_an_unclassified_error_is_internal_not_guessed() -> None:
    """``principal_not_resolved`` must not borrow a neighbouring family: REST
    answers it 500 on purpose, and a family that disagreed would send an
    operator to inspect a credential that was never at fault."""
    assert PrincipalNotResolved("x").family is ErrorFamily.INTERNAL


def test_an_app_defined_code_inherits_the_family_it_subclasses() -> None:
    assert PlanHashMismatch("x").family is ErrorFamily.CONFLICT
    assert PlanUnrecognisedError("x").family is ErrorFamily.INTERNAL


def test_an_app_rate_limit_is_a_rate_limit_on_every_surface() -> None:
    """One classification, three spellings: 429, family ``unavailable``, exit 6.

    The app named its own code; none of the three may disagree about what kind
    of refusal that is, or the retry semantics are lost to a script.
    """
    exc = QuotaExceeded("over quota", retry_after=30.0, details={"limit": 3})

    assert exc.family is ErrorFamily.UNAVAILABLE
    assert status_for(exc) == 429
    assert exit_code(exc) == 6

    refusal = exc.refusal().to_dict()
    assert refusal["code"] == "quota_exceeded"
    assert refusal["family"] == "unavailable"
    assert refusal["retry_after"] == 30.0


def test_the_retry_hint_is_beside_details_on_every_surface() -> None:
    """A sibling of ``details``, never buried in it: MCP's ``structuredContent``
    is the same object, and REST puts it in the same field plus ``Retry-After``."""
    payload = (
        QuotaExceeded("over quota", retry_after=30.0, details={"limit": 3}).refusal().to_dict()
    )
    assert payload["details"] == {"limit": 3}
    assert payload["retry_after"] == 30.0


def test_a_non_rate_unavailable_is_the_family_number_and_503() -> None:
    """Without the rate-limit class there is no retry-now answer: 503 and exit 7."""
    exc = CapacityExhausted("no capacity")
    assert exc.family is ErrorFamily.UNAVAILABLE
    assert status_for(exc) == 503
    assert exit_code(exc) == 7


@pytest.mark.parametrize(
    "exc",
    [
        Unauthenticated("x"),
        PermissionDenied("x"),
        ValidationError("x"),
        PayloadTooLarge("x"),
        NotFound("x"),
        DuplicateObject("x"),
        StateConflict("x"),
        RateLimited("x"),
        QuotaExceeded("x"),
        RequestTimeout("x"),
        ServiceUnavailable("x"),
        CapacityExhausted("x"),
        PrincipalNotResolved("x"),
    ],
)
def test_the_family_agrees_with_the_http_status(exc: AgentplaneError) -> None:
    assert STATUS_FAMILIES[status_for(exc)] is exc.family


def test_the_refusal_carries_code_family_message_and_details() -> None:
    refusal = PlanHashMismatch(
        "the plan changed", details={"plan_hash": "abc", "expected": "def"}
    ).refusal()

    assert refusal.to_dict() == {
        "code": "plan_hash_mismatch",
        "family": "conflict",
        "message": "the plan changed",
        "details": {"plan_hash": "abc", "expected": "def"},
    }
    assert refusal.sentence() == "plan_hash_mismatch: the plan changed"


def test_the_retry_hint_survives_the_projection() -> None:
    payload = RateLimited("slow down", retry_after=30.0).refusal().to_dict()
    assert payload["retry_after"] == 30.0


def test_details_are_bounded_and_never_stringified_from_objects() -> None:
    """A driver handle or an exception has no JSON form, so its ``str`` — which
    is exactly the text that must stay in the log — is dropped instead."""
    refusal = PlanHashMismatch(
        "x",
        details={
            "handle": object(),
            "driver_text": RuntimeError("password authentication failed"),
            "long": "y" * 400,
            "many": list(range(100)),
            "nested": {"ok": 1, "bad": object()},
            "infinite": float("inf"),
            "binary": b"\x00\x01",
        },
    ).refusal()

    details = dict(refusal.details)
    assert "handle" not in details
    assert "driver_text" not in details
    assert "infinite" not in details
    assert "binary" not in details
    assert details["long"] == "y" * 256
    assert details["many"] == list(range(16))
    assert details["nested"] == {"ok": 1}


def test_more_keys_than_the_limit_are_cut_rather_than_grown() -> None:
    details = {f"k{index}": index for index in range(100)}
    assert len(Refusal.bound(details)) == 16


def test_a_declared_allow_list_decides_what_leaves_the_process() -> None:
    class Declared(StateConflict):
        declared_details = frozenset({"plan_hash"})

    refusal = Declared("x", details={"plan_hash": "abc", "db_dsn": "postgres://u:p@h"}).refusal()

    assert dict(refusal.details) == {"plan_hash": "abc"}


def test_the_framework_declares_its_own_redirect_detail() -> None:
    exc = ReauthenticationRequired("sign in again", redirect_url="/step-up")
    assert exc.reported_details() == {"redirect_url": "/step-up"}


def test_an_undeclared_error_reports_every_detail_it_was_given() -> None:
    assert StateConflict("x", details={"a": 1, "b": 2}).reported_details() == {"a": 1, "b": 2}


@dataclass
class _Unrelated:
    value: int


def test_bounding_keeps_plain_data_and_drops_the_rest() -> None:
    """The walk itself, driven directly: one entry per JSON-safe shape."""
    bounded = Refusal.bound(
        {
            "text": "ok",
            "flag": False,
            "count": 3,
            "ratio": 0.5,
            "nothing": None,
            "unrelated": _Unrelated(1),
            "items": ["a", None],
        }
    )

    assert bounded == {
        "text": "ok",
        "flag": False,
        "count": 3,
        "ratio": 0.5,
        "nothing": None,
        "items": ["a", None],
    }
