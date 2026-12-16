# tests/unit/security/test_identity.py
"""The single exit for "who is calling", and its two bindings.

The projection half is here too: it is the one piece of per-request state that
is *not* the identity, and the message it produces when nobody resolved it is
what an operator reads first.
"""

from __future__ import annotations

import pytest

from rhosocial.agentplane import PrincipalNotResolved, Unauthenticated
from rhosocial.agentplane.security import identity as module
from rhosocial.agentplane.security.identity import (
    current_central_user_id,
    current_principal,
    current_principal_id,
    ensure_principal_id,
    publish_principal_id,
    register_projection_resolver,
    registered_projection_resolver,
    reset_cli_principal,
    reset_current_principal,
    set_cli_principal,
    set_current_principal,
)


def make(central_user_id: str = "u-123", **kwargs):
    from rhosocial.agentplane import SELF_ISSUED, Principal

    return Principal(central_user_id=central_user_id, client_id=SELF_ISSUED, **kwargs)


@pytest.fixture
def clean_projection(monkeypatch: pytest.MonkeyPatch):
    """Empty the resolver registration for the duration of one test.

    The holder is a one-slot list and the module has no unregister by design — a
    process serves one service, so a second registration is a bug it refuses.
    Rebinding the module attribute is the test's business, not API.
    """
    monkeypatch.setattr(module, "_projection_resolver", [])
    token = module._principal_id.set(None)
    try:
        yield module
    finally:
        module._principal_id.reset(token)


def test_no_identity_fails_closed() -> None:
    """There is no fallback. A caller that catches this and carries on has
    removed the only barrier this design has."""
    with pytest.raises(Unauthenticated, match="no verified identity"):
        current_principal()


def test_request_binding_is_visible() -> None:
    token = set_current_principal(make("u-7"))

    assert current_principal().central_user_id == "u-7"
    assert current_principal().subject == "u-7"

    reset_current_principal(token)
    with pytest.raises(Unauthenticated):
        current_principal()


def test_cli_binding_is_visible() -> None:
    token = set_cli_principal(make("u-cli"))

    assert current_principal().central_user_id == "u-cli"

    reset_cli_principal(token)
    with pytest.raises(Unauthenticated):
        current_principal()


def test_the_two_bindings_do_not_collide() -> None:
    """A CLI process must never overwrite — or be overwritten by — a value set
    on the request path. They are separate ContextVars for exactly that reason."""
    http = set_current_principal(make("u-http"))
    cli = set_cli_principal(make("u-cli"))

    assert current_principal().central_user_id == "u-http"

    reset_cli_principal(cli)
    assert current_principal().central_user_id == "u-http"

    reset_current_principal(http)
    with pytest.raises(Unauthenticated):
        current_principal()


def test_binding_is_nested_scoped_not_leaked() -> None:
    """Resetting restores the previous value rather than clearing it, so a
    request-scoped binding cannot erase an outer one."""
    outer = set_current_principal(make("outer"))
    inner = set_current_principal(make("inner"))
    assert current_principal().central_user_id == "inner"

    reset_current_principal(inner)
    assert current_principal().central_user_id == "outer"

    reset_current_principal(outer)


def test_central_user_id_needs_no_lookup() -> None:
    token = set_current_principal(make("u-42"))

    assert current_central_user_id() == "u-42"

    reset_current_principal(token)


def test_principal_is_frozen() -> None:
    """It is handed to code that writes it into WHERE clauses; a mutable
    identity is a mutable authorization decision."""
    principal = make()

    with pytest.raises((AttributeError, TypeError)):
        principal.central_user_id = "someone-else"


def test_has_scope() -> None:
    principal = make(scopes=frozenset({"a:read"}))

    assert principal.has_scope("a:read") is True
    assert principal.has_scope("a:write") is False


def test_string_form_is_for_logs_only() -> None:
    assert str(make("u-1")) == "u-1 via self"


def test_principal_defaults() -> None:
    from rhosocial.agentplane import SELF_ISSUED, Principal

    principal = Principal(central_user_id="u-1", client_id="c")

    assert principal.scopes == frozenset()
    assert principal.issuer == ""
    assert principal.resource == ""
    assert principal.expires_at is None
    assert principal.token_id is None
    assert principal.client_id == "c"
    assert SELF_ISSUED


def test_a_principal_needs_a_subject() -> None:
    from rhosocial.agentplane import Principal

    with pytest.raises(TypeError):
        Principal()


def test_the_two_vocabularies_name_the_same_subject() -> None:
    """``subject`` and ``central_user_id`` are one fact under two names.

    A caller moving from the retired MCP package writes the second; the
    framework writes the first. If these were two fields they could disagree.
    """
    from rhosocial.agentplane import Principal

    by_subject = Principal("alice", frozenset({"a:read"}))
    by_central_id = Principal(central_user_id="alice", scopes=frozenset({"a:read"}))

    assert by_subject == by_central_id
    assert by_subject.central_user_id == "alice"


# -- the projection --------------------------------------------------------


async def test_the_projection_is_resolved_once_and_memoised(clean_projection) -> None:
    calls: list[str] = []

    async def resolver(principal) -> int:
        calls.append(principal.subject)
        return 7

    register_projection_resolver(resolver)
    token = set_current_principal(make("u-7"))
    try:
        assert await ensure_principal_id() == 7
        assert await ensure_principal_id() == 7
        assert current_principal_id() == 7
        assert calls == ["u-7"]
    finally:
        reset_current_principal(token)


async def test_the_memo_is_not_written_for_somebody_else(clean_projection) -> None:
    """A management call asking "what is the id for user X" must not answer the
    next ``current_principal_id()`` with X."""

    async def resolver(principal) -> int:
        return 99

    register_projection_resolver(resolver)
    token = set_current_principal(make("u-caller"))
    try:
        assert await ensure_principal_id(make("u-other")) == 99
        with pytest.raises(PrincipalNotResolved):
            current_principal_id()
    finally:
        reset_current_principal(token)


def test_an_unresolved_projection_says_so(clean_projection) -> None:
    token = set_current_principal(make("u-7"))
    try:
        with pytest.raises(PrincipalNotResolved, match="not been resolved"):
            current_principal_id()
    finally:
        reset_current_principal(token)


def test_no_identity_reports_unauthenticated_not_unresolved(clean_projection) -> None:
    with pytest.raises(Unauthenticated):
        current_principal_id()


async def test_no_registered_resolver_is_a_named_configuration_error(clean_projection) -> None:
    from rhosocial.agentplane import ConfigurationError

    token = set_current_principal(make("u-7"))
    try:
        with pytest.raises(ConfigurationError, match="no projection resolver"):
            await ensure_principal_id()
    finally:
        reset_current_principal(token)


def test_a_second_resolver_is_refused(clean_projection) -> None:
    from rhosocial.agentplane import ConfigurationError

    async def first(principal) -> int:
        return 1

    async def second(principal) -> int:
        return 2

    register_projection_resolver(first)
    assert registered_projection_resolver() is first
    with pytest.raises(ConfigurationError, match="already registered"):
        register_projection_resolver(second)
    # Idempotent for the same callable.
    assert register_projection_resolver(first) is first


def test_publish_principal_id_binds_without_a_lookup(clean_projection) -> None:
    from rhosocial.agentplane.security.identity import clear_principal_id

    token = set_current_principal(make("u-7"))
    published = publish_principal_id(11)
    try:
        assert current_principal_id() == 11
    finally:
        clear_principal_id(published)
        reset_current_principal(token)
    with pytest.raises(Unauthenticated):
        current_principal_id()
