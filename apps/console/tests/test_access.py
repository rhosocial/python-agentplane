# apps/console/tests/test_access.py
"""The console's one policy object: scopes, realm roles, and the closed set."""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rhosocial.agentplane_console.access import (  # noqa: E402
    AccessPolicy,
    ConsolePermissions,
)

from rhosocial.agentplane.security.base import Principal  # noqa: E402


def _policy() -> AccessPolicy:
    return AccessPolicy(admin_scope="console.admin:admin", admin_role="console-admin")


def test_an_admin_scope_holds_every_permission() -> None:
    principal = Principal("alice", frozenset({ConsolePermissions.ADMIN}), claims={})

    policy = _policy()

    assert policy.is_admin(principal)
    assert policy.permissions(principal) == ConsolePermissions.ALL
    assert policy.can(principal, ConsolePermissions.GROUPS_WRITE)


def test_a_realm_role_marks_an_administrator() -> None:
    principal = Principal(
        "alice",
        frozenset(),
        claims={"realm_access": {"roles": ["console-admin"]}},
    )

    policy = _policy()

    assert policy.is_admin(principal)
    assert policy.can(principal, ConsolePermissions.AUDIT_READ)


def test_a_read_scope_grants_only_its_page() -> None:
    principal = Principal("machine", frozenset({"console.users:read"}), claims={})

    policy = _policy()

    assert policy.can(principal, ConsolePermissions.USERS_READ)
    assert not policy.can(principal, ConsolePermissions.USERS_WRITE)
    assert not policy.can(principal, ConsolePermissions.GROUPS_READ)
    assert not policy.is_admin(principal)


def test_an_unknown_scope_grants_nothing() -> None:
    principal = Principal("machine", frozenset({"ghat.repos:read"}), claims={})

    assert _policy().permissions(principal) == frozenset()


def test_no_principal_holds_nothing() -> None:
    policy = _policy()

    assert not policy.is_admin(None)
    assert policy.permissions(None) == frozenset()
    assert not policy.can(None, ConsolePermissions.USERS_READ)
