# tests/unit/test_assist_sessions.py
"""The session store port, its views and the in-memory implementation.

No database, no network: the port is exercised through the reference
in-memory store, including its optimistic lock, its read-only archive and its
contiguous sequence numbers.
"""

from __future__ import annotations

import asyncio
import json
from uuid import UUID, uuid4

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    InMemorySessionStore,
    Message,
    Role,
    Session,
    SessionAppend,
    SessionArchived,
    SessionConflict,
    SessionNotFound,
    SessionPage,
    SessionStore,
    SessionSummaryAdvance,
    TextPart,
)

SESSION_ID = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")


def make_session(owner: str = "alice") -> Session:
    return Session(id=uuid4(), owner=owner)


def make_message(text: str = "hello") -> Message:
    return Message(role=Role.USER, parts=(TextPart(id=f"part-{text}", text=text),))


def stored_message(seq: int, text: str = "hello") -> Message:
    return Message(role=Role.USER, parts=(TextPart(id=f"part-{seq}", text=text),), seq=seq)


def json_round_trip(value, decoder):
    return decoder(json.loads(json.dumps(value.to_json())))


def sample_page() -> SessionPage:
    return SessionPage(
        session=Session(id=SESSION_ID, owner="alice", revision=4),
        messages=(stored_message(3, "third"), stored_message(4, "fourth")),
        summary="Earlier turns",
        summarized_through=2,
        has_more=True,
    )


def sample_append() -> SessionAppend:
    return SessionAppend(
        session_id=SESSION_ID,
        expected_revision=4,
        messages=(make_message("one"), make_message("two")),
    )


def sample_summary_advance() -> SessionSummaryAdvance:
    return SessionSummaryAdvance(
        session_id=SESSION_ID,
        expected_revision=4,
        summary="Earlier turns",
        summarized_through=2,
    )


VIEWS = [
    (sample_page(), SessionPage.from_json),
    (sample_append(), SessionAppend.from_json),
    (sample_summary_advance(), SessionSummaryAdvance.from_json),
]


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_views_round_trip(value, decoder) -> None:
    assert json_round_trip(value, decoder) == value


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_views_reject_unknown_fields(value, decoder) -> None:
    payload = value.to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        decoder(payload)


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_views_reject_a_missing_field(value, decoder) -> None:
    payload = value.to_json()
    del payload["schema_version"]
    with pytest.raises(ValueError):
        decoder(payload)


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_views_reject_a_foreign_schema_version(value, decoder) -> None:
    payload = value.to_json()
    payload["schema_version"] = 99
    with pytest.raises(ValueError):
        decoder(payload)


def test_views_carry_the_schema_version() -> None:
    for value, _ in VIEWS:
        assert value.to_json()["schema_version"] == 1


def test_a_page_projects_the_session_revision() -> None:
    assert sample_page().revision == 4


def test_session_append_needs_at_least_one_message() -> None:
    with pytest.raises(ValidationError):
        SessionAppend(uuid4(), 0, ())


def test_session_append_is_bounded() -> None:
    message = make_message()
    accepted = (message,) * SessionAppend.MAX_MESSAGES
    assert len(SessionAppend(uuid4(), 0, accepted).messages) == SessionAppend.MAX_MESSAGES
    with pytest.raises(ValidationError):
        SessionAppend(uuid4(), 0, (message,) * (SessionAppend.MAX_MESSAGES + 1))


def test_session_append_refuses_messages_that_already_have_a_seq() -> None:
    with pytest.raises(ValidationError):
        SessionAppend(uuid4(), 0, (stored_message(1),))


def test_session_append_validates_its_header() -> None:
    with pytest.raises(ValidationError):
        SessionAppend("not-a-uuid", 0, (make_message(),))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        SessionAppend(uuid4(), -1, (make_message(),))


def test_session_append_refuses_a_foreign_message() -> None:
    with pytest.raises(ValidationError):
        SessionAppend(uuid4(), 0, ({"role": "user"},))  # type: ignore[arg-type]


def test_summary_advance_validates_its_fields() -> None:
    with pytest.raises(ValidationError):
        SessionSummaryAdvance(uuid4(), 0, "", 0)
    with pytest.raises(ValidationError):
        SessionSummaryAdvance(uuid4(), 0, "summary", -1)
    with pytest.raises(ValidationError):
        SessionSummaryAdvance(uuid4(), -1, "summary", 0)
    with pytest.raises(ValidationError):
        SessionSummaryAdvance("not-a-uuid", 0, "summary", 0)  # type: ignore[arg-type]


def test_a_page_needs_sequenced_ordered_messages() -> None:
    session = make_session()
    with pytest.raises(ValidationError):
        SessionPage(session=session, messages=(make_message(),))
    with pytest.raises(ValidationError):
        SessionPage(session=session, messages=(stored_message(2), stored_message(1)))
    with pytest.raises(ValidationError):
        SessionPage(session=session, messages=(stored_message(1), stored_message(1)))


def test_a_page_validates_its_scalars() -> None:
    session = make_session()
    with pytest.raises(ValidationError):
        SessionPage(session="not a session")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        SessionPage(session=session, summary="")
    with pytest.raises(ValidationError):
        SessionPage(session=session, summarized_through=-1)
    with pytest.raises(ValidationError):
        SessionPage(session=session, has_more="yes")  # type: ignore[arg-type]


async def test_the_memory_store_satisfies_the_port() -> None:
    assert isinstance(InMemorySessionStore(), SessionStore)


async def test_create_and_get() -> None:
    store = InMemorySessionStore()
    session = make_session()
    assert await store.create(session) == session
    assert await store.get(session.id) == session
    assert await store.get(uuid4()) is None


async def test_create_requires_a_session() -> None:
    with pytest.raises(ValidationError):
        await InMemorySessionStore().create({"id": "x"})  # type: ignore[arg-type]


async def test_create_refuses_a_duplicate_id() -> None:
    store = InMemorySessionStore()
    session = make_session()
    await store.create(session)
    with pytest.raises(SessionConflict) as caught:
        await store.create(session)
    assert caught.value.expected_revision == 0
    assert caught.value.actual_revision == 0
    assert caught.value.session_id == session.id


async def test_append_assigns_contiguous_sequence_numbers() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    first = await store.append(SessionAppend(session.id, 0, (make_message("a"), make_message("b"))))
    assert [message.seq for message in first.messages] == [1, 2]
    assert first.session.revision == 1
    assert first.revision == 1
    second = await store.append(SessionAppend(session.id, 1, (make_message("c"),)))
    assert [message.seq for message in second.messages] == [3]
    assert second.session.revision == 2
    page = await store.page(session.id, limit=10)
    assert [message.seq for message in page.messages] == [1, 2, 3]


async def test_append_stores_copies_with_their_seq() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    message = make_message()
    page = await store.append(SessionAppend(session.id, 0, (message,)))
    assert message.seq is None
    assert page.messages[0].seq == 1


async def test_concurrent_appends_at_one_revision_have_one_winner() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    first = SessionAppend(session.id, 0, (make_message("a"),))
    second = SessionAppend(session.id, 0, (make_message("b"),))
    results = await asyncio.gather(
        store.append(first), store.append(second), return_exceptions=True
    )
    winners = [result for result in results if isinstance(result, SessionPage)]
    losers = [result for result in results if isinstance(result, SessionConflict)]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0].expected_revision == 0
    assert losers[0].actual_revision == 1
    page = await store.page(session.id, limit=10)
    assert len(page.messages) == 1


async def test_a_stale_revision_is_a_conflict() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message(),)))
    with pytest.raises(SessionConflict) as caught:
        await store.append(SessionAppend(session.id, 0, (make_message(),)))
    assert caught.value.expected_revision == 0
    assert caught.value.actual_revision == 1


async def test_append_to_an_unknown_session_is_not_found() -> None:
    store = InMemorySessionStore()
    with pytest.raises(SessionNotFound):
        await store.append(SessionAppend(uuid4(), 0, (make_message(),)))


async def test_archive_makes_the_session_read_only() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message(),)))
    archived = await store.archive(session.id, expected_revision=1)
    assert archived.revision == 2
    with pytest.raises(SessionArchived):
        await store.append(SessionAppend(session.id, 2, (make_message(),)))
    with pytest.raises(SessionArchived):
        await store.advance_summary(SessionSummaryAdvance(session.id, 2, "summary", 1))
    with pytest.raises(SessionArchived):
        await store.archive(session.id, expected_revision=2)
    assert (await store.get(session.id)).revision == 2
    page = await store.page(session.id, limit=10)
    assert [message.seq for message in page.messages] == [1]


async def test_archived_is_reported_before_a_stale_revision() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.archive(session.id, expected_revision=0)
    with pytest.raises(SessionArchived):
        await store.append(SessionAppend(session.id, 0, (make_message(),)))


async def test_archive_checks_the_revision() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    with pytest.raises(SessionConflict):
        await store.archive(session.id, expected_revision=3)
    page = await store.page(session.id, limit=1)
    assert page.revision == 0
    assert (await store.archive(session.id, expected_revision=0)).revision == 1


async def test_archive_of_an_unknown_session_is_not_found() -> None:
    with pytest.raises(SessionNotFound):
        await InMemorySessionStore().archive(uuid4(), expected_revision=0)


async def test_summary_advances_and_is_visible_on_the_page() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message("a"), make_message("b"))))
    advanced = await store.advance_summary(SessionSummaryAdvance(session.id, 1, "they talked", 2))
    assert advanced.revision == 2
    page = await store.page(session.id, limit=10)
    assert page.summary == "they talked"
    assert page.summarized_through == 2
    assert page.revision == 2


async def test_summary_cannot_move_back() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message("a"), make_message("b"))))
    await store.advance_summary(SessionSummaryAdvance(session.id, 1, "they talked", 2))
    with pytest.raises(ValidationError):
        await store.advance_summary(SessionSummaryAdvance(session.id, 2, "older", 1))
    page = await store.page(session.id, limit=10)
    assert page.summary == "they talked"
    assert page.summarized_through == 2


async def test_summary_cannot_pass_the_last_message() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message(),)))
    with pytest.raises(ValidationError):
        await store.advance_summary(SessionSummaryAdvance(session.id, 1, "ahead", 2))


async def test_summary_requires_the_current_revision() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    with pytest.raises(SessionConflict):
        await store.advance_summary(SessionSummaryAdvance(session.id, 5, "summary", 0))


async def test_pagination_is_bounded_by_limit_and_after_seq() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    messages = tuple(make_message(str(index)) for index in range(5))
    await store.append(SessionAppend(session.id, 0, messages))
    first = await store.page(session.id, limit=2)
    assert [message.seq for message in first.messages] == [1, 2]
    assert first.has_more
    second = await store.page(session.id, limit=2, after_seq=2)
    assert [message.seq for message in second.messages] == [3, 4]
    assert second.has_more
    last = await store.page(session.id, limit=2, after_seq=4)
    assert [message.seq for message in last.messages] == [5]
    assert not last.has_more
    empty = await store.page(session.id, limit=2, after_seq=5)
    assert empty.messages == ()
    assert not empty.has_more


async def test_page_of_an_unknown_session_is_none() -> None:
    assert await InMemorySessionStore().page(uuid4(), limit=1) is None


async def test_page_rejects_invalid_bounds() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    with pytest.raises(ValidationError):
        await store.page(session.id, limit=0)
    with pytest.raises(ValidationError):
        await store.page(session.id, limit=1, after_seq=-1)


async def test_a_stored_page_round_trips_through_json() -> None:
    store = InMemorySessionStore()
    session = await store.create(make_session())
    await store.append(SessionAppend(session.id, 0, (make_message("a"),)))
    await store.advance_summary(SessionSummaryAdvance(session.id, 1, "summary", 1))
    page = await store.page(session.id, limit=10)
    assert json_round_trip(page, SessionPage.from_json) == page


async def test_the_store_does_not_interpret_the_owner() -> None:
    store = InMemorySessionStore()
    alice = await store.create(make_session("alice"))
    bob = await store.create(make_session("bob"))
    await store.append(SessionAppend(bob.id, 0, (make_message(),)))
    alice_stored = await store.get(alice.id)
    bob_stored = await store.get(bob.id)
    assert alice_stored is not None and alice_stored.owner == "alice"
    assert bob_stored is not None and bob_stored.owner == "bob"
    alice_page = await store.page(alice.id, limit=1)
    assert alice_page is not None and alice_page.messages == ()
