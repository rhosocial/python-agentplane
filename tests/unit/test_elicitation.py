# tests/unit/test_elicitation.py
"""URL elicitation: what may be asked, what the answer means, who gets told.

Three boundaries are pinned here, because each one is a place where a
convenience would turn into a wrong answer:

* a declared capability is not a delivery path -- without a back channel the
  action layer must not even try, because the failure is knowable in advance;
* an answer outside ``accept`` / ``decline`` / ``cancel`` is never consent, and
  the link falls back to being printed;
* a completion notification belongs to the conversation that was actually
  shown the link, once, and to nobody else.
"""

from __future__ import annotations

import logging
from types import SimpleNamespace

import pytest
from mcp.shared.exceptions import NoBackChannelError

from rhosocial.agentplane import ActionContext, DelegatedWaitInput, UsageEntry
from rhosocial.agentplane.errors import (
    ElicitationInvalidResponse,
    ElicitationUnavailable,
)
from rhosocial.agentplane.security.delegated.actions.async_ import (
    AsyncWaitForDelegatedLink,
    request_elicitation,
)
from rhosocial.agentplane.security.delegated.store.async_ import (
    AsyncInMemoryDelegatedLinkStore,
)
from rhosocial.agentplane.shell.mcp.async_ import _SdkElicitation

USAGE = UsageEntry(
    purpose="update_card", ttl_seconds=60, target="card.update", subject_binding=False
)
MESSAGE = "Approve Rotate a token at https://web.example"
LINK_URL = "https://web.example/auth/delegated/abc"


# --- fakes --------------------------------------------------------------------


class _Caps:
    def __init__(self, *, url_capability: bool) -> None:
        self.elicitation = SimpleNamespace(url={} if url_capability else None)


class _FakeSession:
    """One MCP session: the capability, the back channel, one live connection."""

    def __init__(self, *, can_send_request: bool = True, url_capability: bool = True) -> None:
        self.client_capabilities = _Caps(url_capability=url_capability)
        self.can_send_request = can_send_request
        self._connection = object()


class _FakeSdkContext:
    """The slice of the SDK's ``Context`` that the elicitation adapter reads."""

    def __init__(
        self,
        session: object,
        *,
        answer: object = None,
        error: BaseException | None = None,
    ) -> None:
        self.session = session
        self.answer = SimpleNamespace(action="accept") if answer is None else answer
        self.error = error
        self.calls: list[dict[str, object]] = []

    async def elicit_url(self, **kwargs: object) -> object:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.answer


class _FakeElicitation:
    """The action layer's capability, as a shell would supply it."""

    def __init__(
        self,
        *,
        session: str = "conversation-1",
        supports: bool = True,
        answer: object = "accept",
    ) -> None:
        self.session = session
        self.supports_url = supports
        self.answer = answer
        self.calls: list[tuple[str, str, str]] = []
        self.completed: list[str] = []

    async def url(self, message: str, url: str, elicitation_id: str) -> str:
        self.calls.append((message, url, elicitation_id))
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer  # type: ignore[return-value]

    async def complete(self, elicitation_id: str) -> None:
        self.completed.append(elicitation_id)


def _store() -> AsyncInMemoryDelegatedLinkStore:
    return AsyncInMemoryDelegatedLinkStore(base_url="https://web.example", usages=(USAGE,))


async def _ask(
    store: AsyncInMemoryDelegatedLinkStore,
    elicitation: object,
    token: str,
) -> str | None:
    return await request_elicitation(
        store,
        ActionContext(transport={"elicitation": elicitation}),
        message=MESSAGE,
        url=LINK_URL,
        elicitation_id=token,
    )


# --- the SDK adapter ----------------------------------------------------------


def test_a_declared_capability_without_a_back_channel_is_unsupported() -> None:
    """A stateless request advertises URL support and still cannot deliver it."""
    context = _FakeSdkContext(_FakeSession(can_send_request=False))

    assert _SdkElicitation(context).supports_url is False


def test_a_back_channel_without_the_capability_is_unsupported() -> None:
    context = _FakeSdkContext(_FakeSession(url_capability=False))

    assert _SdkElicitation(context).supports_url is False


def test_an_unknown_client_is_unsupported() -> None:
    class _Broken:
        @property
        def session(self) -> object:
            raise RuntimeError("no session")

    assert _SdkElicitation(_Broken()).supports_url is False


def test_the_connection_names_one_conversation_and_only_one() -> None:
    """Two requests on one MCP session share the name; another session does not."""
    session = _FakeSession()

    first = _SdkElicitation(_FakeSdkContext(session)).session
    second = _SdkElicitation(_FakeSdkContext(session)).session
    other = _SdkElicitation(_FakeSdkContext(_FakeSession())).session

    assert first and first == second
    assert other != first


def test_a_context_without_a_connection_has_no_conversation() -> None:
    context = _FakeSdkContext(_FakeSession())
    context.session = SimpleNamespace(client_capabilities=None)

    assert _SdkElicitation(context).session == ""


@pytest.mark.parametrize("action", ["accept", "decline", "cancel"])
async def test_every_known_action_is_returned(action: str) -> None:
    context = _FakeSdkContext(_FakeSession(), answer=SimpleNamespace(action=action))

    result = await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")

    assert result == action
    assert context.calls == [{"message": MESSAGE, "url": LINK_URL, "elicitation_id": "token-1"}]


async def test_an_action_enum_is_read_by_value() -> None:
    class _Action:
        value = "decline"

    context = _FakeSdkContext(_FakeSession(), answer=SimpleNamespace(action=_Action()))

    assert await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1") == "decline"


async def test_a_missing_action_is_not_consent() -> None:
    context = _FakeSdkContext(_FakeSession(), answer=SimpleNamespace())

    with pytest.raises(ElicitationInvalidResponse):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


async def test_an_unknown_action_is_refused() -> None:
    context = _FakeSdkContext(_FakeSession(), answer=SimpleNamespace(action="approved"))

    with pytest.raises(ElicitationInvalidResponse):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


async def test_a_single_exchange_is_the_expected_unavailable() -> None:
    """The 2026-07-28 one-shot has no back channel; that is not a bug."""
    context = _FakeSdkContext(_FakeSession(), error=NoBackChannelError("elicitation/create"))

    with pytest.raises(ElicitationUnavailable):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


# --- a session that closes out from under the call ----------------------------


class _Adapter:
    """The action layer's capability, backed by the real SDK adapter.

    The point of the pair is that the classification (expected vs unexpected)
    happens in ``_SdkElicitation`` and the quiet fallback happens in the action
    layer; testing either in isolation would not prove the log stays clean.
    """

    def __init__(self, context: object) -> None:
        self._impl = _SdkElicitation(context)
        self.session = self._impl.session
        self.supports_url = self._impl.supports_url

    async def url(self, message: str, url: str, elicitation_id: str) -> str:
        return await self._impl.url(message, url, elicitation_id)

    async def complete(self, elicitation_id: str) -> None:
        await self._impl.complete(elicitation_id)


def _closed_connection_error():
    from mcp.shared.exceptions import MCPError
    from mcp_types import CONNECTION_CLOSED

    return MCPError(code=CONNECTION_CLOSED, message="Connection closed")


async def test_a_closed_session_is_the_expected_unavailable() -> None:
    """The JSON-RPC dispatcher answers ``CONNECTION_CLOSED`` after the peer left.

    Nobody can answer a request on a session that is gone, which is the same
    situation as "this transport has no back channel": normalize it so callers
    have one expected shape to handle.
    """
    context = _FakeSdkContext(_FakeSession(), error=_closed_connection_error())

    with pytest.raises(ElicitationUnavailable):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


async def test_a_closed_memory_stream_is_the_expected_unavailable() -> None:
    """anyio's stream errors are the other spelling of "the peer went away"."""
    import anyio

    context = _FakeSdkContext(_FakeSession(), error=anyio.ClosedResourceError())

    with pytest.raises(ElicitationUnavailable):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


async def test_an_unknown_failure_is_not_reclassified() -> None:
    """A blanket catch here would turn a bug in this module into "the client
    could not answer", and the action layer would stop warning about it."""
    context = _FakeSdkContext(_FakeSession(), error=RuntimeError("tLS handshake"))

    with pytest.raises(RuntimeError, match="tLS handshake"):
        await _SdkElicitation(context).url(MESSAGE, LINK_URL, "token-1")


async def test_a_session_closed_mid_call_falls_back_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The stage-3 finding: an external close was logged with a stack trace.

    It is an expected unavailability, so the log stays at debug and the link is
    still shown in the tool result.
    """
    store = _store()
    link = await store.issue(purpose="update_card")
    adapter = _Adapter(_FakeSdkContext(_FakeSession(), error=_closed_connection_error()))

    with caplog.at_level(logging.DEBUG):
        result = await _ask(store, adapter, link.uuid)

    assert result is None
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]
    assert await store.state(link.uuid) == "pending"


# --- the action-layer boundary ------------------------------------------------


async def test_no_capability_falls_back_without_recording_anything() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    result = await request_elicitation(
        store,
        ActionContext(),
        message=MESSAGE,
        url=LINK_URL,
        elicitation_id=link.uuid,
    )

    assert result is None
    assert await store.claim_elicitation_completion(link.uuid, session="conversation-1") is False


async def test_an_unsupported_client_is_never_asked() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    elicitation = _FakeElicitation(supports=False)

    assert await _ask(store, elicitation, link.uuid) is None
    assert elicitation.calls == []


@pytest.mark.parametrize("action", ["accept", "decline", "cancel"])
async def test_each_action_is_delivered_and_recorded(action: str) -> None:
    """The three answers are equally "the host was asked"."""
    store = _store()
    link = await store.issue(purpose="update_card")

    assert await _ask(store, _FakeElicitation(answer=action), link.uuid) == action
    assert await store.state(link.uuid) == "pending"
    assert await store.claim_elicitation_completion(link.uuid, session="conversation-1") is True
    assert await store.claim_elicitation_completion(link.uuid, session="conversation-2") is False


async def test_a_missing_action_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    with caplog.at_level(logging.WARNING):
        result = await _ask(store, _FakeElicitation(answer=None), link.uuid)

    assert result is None
    assert "URL elicitation with" in caplog.text
    # Nothing is recorded, so no conversation will be told the interaction ended.
    assert await store.claim_elicitation_completion(link.uuid, session="conversation-1") is False


async def test_expected_unavailability_is_quiet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    with caplog.at_level(logging.DEBUG):
        result = await _ask(
            store,
            _FakeElicitation(answer=ElicitationUnavailable("no back channel")),
            link.uuid,
        )

    assert result is None
    assert not [record for record in caplog.records if record.levelno >= logging.WARNING]


async def test_an_unexpected_failure_warns_and_falls_back(
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    with caplog.at_level(logging.WARNING):
        result = await _ask(
            store, _FakeElicitation(answer=RuntimeError("transport died")), link.uuid
        )

    assert result is None
    assert "URL elicitation failed" in caplog.text
    assert await store.state(link.uuid) == "pending"


async def test_an_unreadable_capability_falls_back(caplog: pytest.LogCaptureFixture) -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    class _Broken:
        @property
        def supports_url(self) -> bool:
            raise RuntimeError("not readable")

    with caplog.at_level(logging.WARNING):
        assert await _ask(store, _Broken(), link.uuid) is None

    assert "capability could not be read" in caplog.text


async def test_a_recording_failure_still_returns_the_answer(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The host did show the link; a bookkeeping failure must not hide that."""

    class _UnwritableStore(AsyncInMemoryDelegatedLinkStore):
        async def record_elicitation(self, token: str, *, session: str) -> None:
            raise RuntimeError("store is down")

    store = _UnwritableStore(base_url="https://web.example", usages=(USAGE,))
    link = await store.issue(purpose="update_card")

    with caplog.at_level(logging.WARNING):
        result = await _ask(store, _FakeElicitation(), link.uuid)

    assert result == "accept"
    assert "could not record" in caplog.text


# --- who is told the interaction ended ---------------------------------------


async def _wait(
    store: AsyncInMemoryDelegatedLinkStore,
    token: str,
    elicitation: object,
) -> dict:
    return await AsyncWaitForDelegatedLink(store).run(
        ActionContext(
            input=DelegatedWaitInput(token, 5),
            transport={"elicitation": elicitation},
        )
    )


async def test_the_delivered_conversation_is_told_once() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    elicitation = _FakeElicitation(session="conversation-1")
    await _ask(store, elicitation, link.uuid)
    await store.decide(link.uuid, decision="approve")

    first = await _wait(store, link.uuid, elicitation)
    second = await _wait(store, link.uuid, elicitation)

    assert first == {"status": "completed", "data": {"uuid": link.uuid}}
    assert second == first
    assert elicitation.completed == [link.uuid]


async def test_a_conversation_that_was_never_asked_is_not_told() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")
    await store.decide(link.uuid, decision="approve")
    elicitation = _FakeElicitation(session="conversation-1")

    result = await _wait(store, link.uuid, elicitation)

    assert result["status"] == "completed"
    assert elicitation.completed == []


async def test_another_conversation_is_not_told() -> None:
    """Two sessions, one link: only the one that saw it hears about the outcome."""
    store = _store()
    link = await store.issue(purpose="update_card")
    asked = _FakeElicitation(session="conversation-1")
    await _ask(store, asked, link.uuid)
    await store.decide(link.uuid, decision="deny")
    other = _FakeElicitation(session="conversation-2")

    result = await _wait(store, link.uuid, other)

    assert result == {"status": "declined", "data": None}
    assert other.completed == []


async def test_a_failed_notification_does_not_change_the_terminal_answer() -> None:
    class _BrokenComplete(_FakeElicitation):
        async def complete(self, elicitation_id: str) -> None:
            raise RuntimeError("client gone")

    store = _store()
    link = await store.issue(purpose="update_card")
    elicitation = _BrokenComplete(session="conversation-1")
    await _ask(store, elicitation, link.uuid)
    await store.decide(link.uuid, decision="approve")

    assert await _wait(store, link.uuid, elicitation) == {
        "status": "completed",
        "data": {"uuid": link.uuid},
    }


async def test_the_delivery_record_keeps_the_first_conversation() -> None:
    """A link is issued once; a second claim cannot redirect its notification."""
    store = _store()
    link = await store.issue(purpose="update_card")

    await store.record_elicitation(link.uuid, session="conversation-1")
    await store.record_elicitation(link.uuid, session="conversation-2")

    assert await store.claim_elicitation_completion(link.uuid, session="conversation-2") is False
    assert await store.claim_elicitation_completion(link.uuid, session="conversation-1") is True


async def test_an_unknown_token_records_and_claims_nothing() -> None:
    store = _store()

    await store.record_elicitation("nope", session="conversation-1")

    assert await store.claim_elicitation_completion("nope", session="conversation-1") is False


async def test_an_empty_session_is_never_a_conversation() -> None:
    store = _store()
    link = await store.issue(purpose="update_card")

    await store.record_elicitation(link.uuid, session="")

    assert await store.claim_elicitation_completion(link.uuid, session="") is False
