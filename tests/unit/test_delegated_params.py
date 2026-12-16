# tests/unit/test_delegated_params.py
"""What an approval covers is a digest, and the comparison is exact."""

from __future__ import annotations

from types import SimpleNamespace

from rhosocial.agentplane.security.delegated.base import (
    actor_requester,
    params_digest,
    params_match,
)


def test_the_digest_ignores_key_order_and_nesting_order() -> None:
    first = {"repository": "acme/demo", "options": {"a": 1, "b": [1, 2]}}
    second = {"options": {"b": [1, 2], "a": 1}, "repository": "acme/demo"}

    assert params_digest(first) == params_digest(second)
    assert len(params_digest(first)) == 64


def test_a_changed_value_changes_the_digest() -> None:
    assert params_digest({"name": "alice-pat"}) != params_digest({"name": "bob-pat"})


def test_extra_or_missing_keys_do_not_match() -> None:
    approved = {"credential_name": "alice-pat"}

    assert params_match(approved, {"credential_name": "alice-pat"})
    assert not params_match(approved, {"credential_name": "alice-pat", "token": "x"})
    assert not params_match(approved, {})
    assert not params_match(None, {"credential_name": "alice-pat"})


def test_the_requester_comes_from_the_transport_then_the_identity() -> None:
    from_transport = SimpleNamespace(
        transport={"requester": "tracker-mcp/agent-1"},
        resources={"requester": "ignored"},
        identity=SimpleNamespace(subject="alice"),
    )
    from_identity = SimpleNamespace(
        transport={},
        resources={},
        identity=SimpleNamespace(subject="alice"),
    )
    anonymous = SimpleNamespace(transport={}, resources={}, identity=None)

    assert actor_requester(from_transport) == "tracker-mcp/agent-1"
    assert actor_requester(from_identity) == "alice"
    assert actor_requester(anonymous) is None
