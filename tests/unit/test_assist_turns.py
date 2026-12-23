# tests/unit/test_assist_turns.py
"""The resumable turn contract and its in-memory implementation.

No database, no network, no sleeping: the port is exercised through the
reference in-memory store with a manually advanced clock, covering seq
monotonicity, replay idempotency, lease expiry and the SSE resume read.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

import pytest

from rhosocial.agentplane import ValidationError
from rhosocial.agentplane.assist import (
    InMemoryTurnStore,
    PartCreated,
    TextPart,
    TurnAppend,
    TurnConflict,
    TurnEvent,
    TurnFinished,
    TurnLeaseExpired,
    TurnNotFound,
    TurnOpen,
    TurnRecord,
    TurnState,
    TurnStore,
)

TURN_ID = UUID("11111111-2222-3333-4444-555555555555")
SESSION_ID = UUID("aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee")
AT = datetime(2026, 12, 23, 10, 0, tzinfo=timezone.utc)
LATER = AT + timedelta(seconds=60)


def event_json(marker: str) -> dict:
    return PartCreated(part=TextPart(id=f"part-{marker}", text=marker)).to_json()


def sample_event(seq: int = 1) -> TurnEvent:
    return TurnEvent(turn_id=TURN_ID, seq=seq, event=event_json("a"), at=AT)


def sample_record(state: TurnState = TurnState.RUNNING) -> TurnRecord:
    return TurnRecord(
        turn_id=TURN_ID,
        session_id=SESSION_ID,
        owner="worker-1",
        state=state,
        started_at=AT,
        updated_at=AT,
        lease_expires_at=LATER,
        last_seq=2,
    )


def sample_open() -> TurnOpen:
    return TurnOpen(session_id=SESSION_ID, owner="worker-1")


def sample_append() -> TurnAppend:
    return TurnAppend(turn_id=TURN_ID, expected_seq=2, events=(event_json("a"), event_json("b")))


def json_round_trip(value, decoder):
    return decoder(json.loads(json.dumps(value.to_json())))


@dataclass
class ManualClock:
    """A clock the test advances, so no lease test ever sleeps."""

    instant: datetime

    def now(self, tz=None):
        if tz is None:
            return self.instant
        return self.instant.astimezone(tz)

    def advance(self, seconds: float) -> None:
        self.instant = self.instant + timedelta(seconds=seconds)


def make_store(lease_seconds: float = 60.0) -> tuple[InMemoryTurnStore, ManualClock]:
    clock = ManualClock(AT)
    return InMemoryTurnStore(clock=clock, lease_seconds=lease_seconds), clock


VIEWS = [
    (sample_event(), TurnEvent.from_json),
    (sample_record(), TurnRecord.from_json),
    (sample_open(), TurnOpen.from_json),
    (sample_append(), TurnAppend.from_json),
]


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_contracts_round_trip_through_json(value, decoder) -> None:
    assert json_round_trip(value, decoder) == value


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_contracts_reject_unknown_fields(value, decoder) -> None:
    payload = value.to_json()
    payload["unexpected"] = 1
    with pytest.raises(ValueError):
        decoder(payload)


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_contracts_reject_a_missing_field(value, decoder) -> None:
    payload = value.to_json()
    del payload["schema_version"]
    with pytest.raises(ValueError):
        decoder(payload)


@pytest.mark.parametrize(("value", "decoder"), VIEWS)
def test_contracts_reject_a_foreign_schema_version(value, decoder) -> None:
    payload = value.to_json()
    payload["schema_version"] = 99
    with pytest.raises(ValueError):
        decoder(payload)


def test_contracts_carry_the_schema_version() -> None:
    for value, _ in VIEWS:
        assert value.to_json()["schema_version"] == 1


def test_a_turn_event_needs_a_positive_seq_and_a_uuid() -> None:
    for seq in (0, -1, True):
        with pytest.raises(ValidationError):
            TurnEvent(turn_id=TURN_ID, seq=seq, event=event_json("a"), at=AT)
    with pytest.raises(ValidationError):
        TurnEvent(turn_id="not-a-uuid", seq=1, event=event_json("a"), at=AT)  # type: ignore[arg-type]


def test_a_turn_event_needs_a_json_object_with_a_kind() -> None:
    with pytest.raises(ValidationError):
        TurnEvent(turn_id=TURN_ID, seq=1, event={"no": "kind"}, at=AT)
    with pytest.raises(ValidationError):
        TurnEvent(turn_id=TURN_ID, seq=1, event=["part.created"], at=AT)  # type: ignore[arg-type]
    with pytest.raises(TypeError):
        TurnEvent(turn_id=TURN_ID, seq=1, event={"kind": "x", "bad": object()}, at=AT)


def test_a_turn_event_is_bounded() -> None:
    event = event_json("a")
    event["payload"] = "x" * TurnEvent.MAX_EVENT_CHARS
    with pytest.raises(ValidationError):
        TurnEvent(turn_id=TURN_ID, seq=1, event=event, at=AT)


def test_a_turn_event_needs_an_aware_instant_and_normalizes_to_utc() -> None:
    with pytest.raises(ValidationError):
        TurnEvent(turn_id=TURN_ID, seq=1, event=event_json("a"), at=AT.replace(tzinfo=None))
    shifted = AT.astimezone(timezone(timedelta(hours=8)))
    assert TurnEvent(turn_id=TURN_ID, seq=1, event=event_json("a"), at=shifted).at == AT


def test_a_turn_record_validates_its_header() -> None:
    with pytest.raises(ValidationError):
        replace(sample_record(), turn_id="not-a-uuid")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        replace(sample_record(), session_id="not-a-uuid")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        replace(sample_record(), owner="")
    with pytest.raises(ValidationError):
        replace(sample_record(), state="running")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        replace(sample_record(), last_seq=-1)
    with pytest.raises(ValidationError):
        replace(sample_record(), last_seq=True)


def test_a_turn_record_needs_aware_ordered_instants() -> None:
    with pytest.raises(ValidationError):
        replace(sample_record(), started_at=AT.replace(tzinfo=None))
    with pytest.raises(ValidationError):
        replace(sample_record(), updated_at=AT - timedelta(seconds=1))


def test_a_turn_record_reports_whether_it_is_terminal() -> None:
    assert not sample_record().finished
    assert sample_record(TurnState.INTERRUPTED).finished


def test_turn_open_validates_its_fields() -> None:
    with pytest.raises(ValidationError):
        TurnOpen(session_id="not-a-uuid", owner="worker")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TurnOpen(session_id=SESSION_ID, owner="")


def test_turn_append_needs_at_least_one_event() -> None:
    with pytest.raises(ValidationError):
        TurnAppend(TURN_ID, 0, ())


def test_turn_append_is_bounded() -> None:
    event = event_json("x")
    accepted = (event,) * TurnAppend.MAX_EVENTS
    assert len(TurnAppend(TURN_ID, 0, accepted).events) == TurnAppend.MAX_EVENTS
    with pytest.raises(ValidationError):
        TurnAppend(TURN_ID, 0, (event,) * (TurnAppend.MAX_EVENTS + 1))


def test_turn_append_validates_its_events() -> None:
    with pytest.raises(ValidationError):
        TurnAppend(TURN_ID, 0, ({"no": "kind"},))
    with pytest.raises(TypeError):
        TurnAppend(TURN_ID, 0, ({"kind": "x", "bad": object()},))


def test_turn_append_validates_its_header() -> None:
    with pytest.raises(ValidationError):
        TurnAppend("not-a-uuid", 0, (event_json("a"),))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        TurnAppend(TURN_ID, -1, (event_json("a"),))


def test_lease_seconds_must_be_positive() -> None:
    with pytest.raises(ValidationError):
        InMemoryTurnStore(lease_seconds=0)
    with pytest.raises(ValidationError):
        InMemoryTurnStore(lease_seconds=float("inf"))


async def test_the_memory_store_satisfies_the_port() -> None:
    assert isinstance(InMemoryTurnStore(), TurnStore)


async def test_open_creates_a_running_turn_with_a_lease() -> None:
    store, _ = make_store(lease_seconds=30)
    record = await store.open(sample_open())
    assert record.state is TurnState.RUNNING
    assert record.last_seq == 0
    assert record.owner == "worker-1"
    assert record.session_id == SESSION_ID
    assert record.started_at == AT
    assert record.updated_at == AT
    assert record.lease_expires_at == AT + timedelta(seconds=30)
    assert await store.record(record.turn_id) == record


async def test_open_requires_a_turn_open() -> None:
    with pytest.raises(ValidationError):
        await InMemoryTurnStore().open({"session_id": str(SESSION_ID), "owner": "x"})  # type: ignore[arg-type]


async def test_append_assigns_contiguous_sequence_numbers() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    first = await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"), event_json("b"))))
    assert first.last_seq == 2
    second = await store.append(TurnAppend(turn.turn_id, 2, (event_json("c"),)))
    assert second.last_seq == 3
    events = await store.events_after(turn.turn_id, 0, limit=10)
    assert [event.seq for event in events] == [1, 2, 3]
    assert [event.event["kind"] for event in events] == ["part.created"] * 3


async def test_append_requires_a_turn_append() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    with pytest.raises(ValidationError):
        await store.append({"turn_id": str(turn.turn_id)})  # type: ignore[arg-type]


async def test_append_checks_the_expected_seq() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    with pytest.raises(TurnConflict) as caught:
        await store.append(TurnAppend(turn.turn_id, 0, (event_json("b"),)))
    assert caught.value.turn_id == turn.turn_id
    assert caught.value.expected_seq == 0
    assert caught.value.actual_seq == 1
    with pytest.raises(TurnConflict):
        await store.append(TurnAppend(turn.turn_id, 5, (event_json("c"),)))
    assert (await store.record(turn.turn_id)).last_seq == 1


async def test_a_replayed_append_returns_the_record_and_stores_nothing() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    batch = TurnAppend(turn.turn_id, 0, (event_json("a"), event_json("b")))
    first = await store.append(batch)
    reordered = TurnAppend(
        turn.turn_id,
        0,
        tuple(dict(reversed(list(event.items()))) for event in batch.events),
    )
    assert await store.append(reordered) == first
    events = await store.events_after(turn.turn_id, 0, limit=10)
    assert [event.seq for event in events] == [1, 2]


async def test_a_conflicting_replay_is_a_conflict() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    with pytest.raises(TurnConflict):
        await store.append(TurnAppend(turn.turn_id, 0, (event_json("other"),)))


async def test_a_finished_turn_refuses_appends_but_still_reads() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    finished = await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=1)
    assert finished.state is TurnState.COMPLETED
    assert finished.finished
    with pytest.raises(TurnFinished) as caught:
        await store.append(TurnAppend(turn.turn_id, 1, (event_json("b"),)))
    assert caught.value.state is TurnState.COMPLETED
    assert [event.seq for event in await store.events_after(turn.turn_id, 0, limit=10)] == [1]
    assert await store.record(turn.turn_id) == finished


async def test_finish_is_terminal_idempotent() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    first = await store.finish(turn.turn_id, TurnState.CANCELLED, expected_seq=0)
    assert await store.finish(turn.turn_id, TurnState.CANCELLED, expected_seq=99) == first
    with pytest.raises(TurnFinished):
        await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=0)


async def test_finish_checks_the_expected_seq() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    with pytest.raises(TurnConflict):
        await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=0)
    assert (await store.record(turn.turn_id)).state is TurnState.RUNNING


async def test_finish_takes_only_a_decided_terminal_state() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    with pytest.raises(ValidationError):
        await store.finish(turn.turn_id, TurnState.RUNNING, expected_seq=0)
    with pytest.raises(ValidationError):
        await store.finish(turn.turn_id, TurnState.INTERRUPTED, expected_seq=0)


async def test_renew_extends_the_lease_without_touching_updated_at() -> None:
    store, clock = make_store(lease_seconds=30)
    turn = await store.open(sample_open())
    clock.advance(10)
    renewed = await store.renew(turn.turn_id, lease_seconds=120)
    assert renewed.lease_expires_at == clock.instant + timedelta(seconds=120)
    assert renewed.updated_at == turn.updated_at


async def test_an_expired_lease_refuses_writes() -> None:
    store, clock = make_store(lease_seconds=30)
    turn = await store.open(sample_open())
    clock.advance(31)
    with pytest.raises(TurnLeaseExpired):
        await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    with pytest.raises(TurnLeaseExpired):
        await store.finish(turn.turn_id, TurnState.COMPLETED, expected_seq=0)
    with pytest.raises(TurnLeaseExpired):
        await store.renew(turn.turn_id, lease_seconds=30)


async def test_renew_never_resurrects_an_expired_lease() -> None:
    store, clock = make_store(lease_seconds=30)
    turn = await store.open(sample_open())
    clock.advance(30)
    with pytest.raises(TurnLeaseExpired) as caught:
        await store.renew(turn.turn_id, lease_seconds=30)
    assert caught.value.lease_expires_at == turn.lease_expires_at
    assert (await store.record(turn.turn_id)).lease_expires_at == turn.lease_expires_at


async def test_expire_marks_lapsed_turns_interrupted() -> None:
    store, clock = make_store(lease_seconds=30)
    first = await store.open(sample_open())
    clock.advance(10)
    second = await store.open(sample_open())
    clock.advance(25)
    expired = await store.expire(clock.instant)
    assert [record.turn_id for record in expired] == [first.turn_id]
    assert expired[0].state is TurnState.INTERRUPTED
    assert expired[0].updated_at == clock.instant
    assert await store.expire(clock.instant) == ()
    with pytest.raises(TurnFinished):
        await store.append(TurnAppend(first.turn_id, 0, (event_json("a"),)))
    assert (await store.renew(second.turn_id, lease_seconds=30)).state is TurnState.RUNNING


async def test_expire_requires_an_aware_instant() -> None:
    store, _ = make_store()
    with pytest.raises(ValidationError):
        await store.expire(datetime(2026, 12, 23, 10, 0))


async def test_events_after_paginates() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(
        TurnAppend(turn.turn_id, 0, tuple(event_json(str(index)) for index in range(5)))
    )
    first = await store.events_after(turn.turn_id, 0, limit=2)
    assert [event.seq for event in first] == [1, 2]
    second = await store.events_after(turn.turn_id, first[-1].seq, limit=2)
    assert [event.seq for event in second] == [3, 4]
    last = await store.events_after(turn.turn_id, 4, limit=2)
    assert [event.seq for event in last] == [5]
    assert await store.events_after(turn.turn_id, 5, limit=2) == ()


async def test_resuming_from_last_event_id_never_repeats() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"), event_json("b"))))
    seen = list(await store.events_after(turn.turn_id, 0, limit=10))
    await store.append(TurnAppend(turn.turn_id, 2, (event_json("c"),)))
    seen += list(await store.events_after(turn.turn_id, seen[-1].seq, limit=10))
    assert [event.seq for event in seen] == [1, 2, 3]


async def test_events_after_validates_its_bounds() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    with pytest.raises(ValidationError):
        await store.events_after(turn.turn_id, 0, limit=0)
    with pytest.raises(ValidationError):
        await store.events_after(turn.turn_id, -1, limit=1)


async def test_unknown_turn_mutations_are_not_found() -> None:
    store, _ = make_store()
    missing = uuid4()
    with pytest.raises(TurnNotFound):
        await store.append(TurnAppend(missing, 0, (event_json("a"),)))
    with pytest.raises(TurnNotFound):
        await store.finish(missing, TurnState.COMPLETED, expected_seq=0)
    with pytest.raises(TurnNotFound):
        await store.renew(missing, lease_seconds=1)
    with pytest.raises(TurnNotFound):
        await store.events_after(missing, 0, limit=1)
    assert await store.record(missing) is None


async def test_concurrent_appends_at_one_seq_have_one_winner() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    first = TurnAppend(turn.turn_id, 0, (event_json("a"),))
    second = TurnAppend(turn.turn_id, 0, (event_json("b"),))
    results = await asyncio.gather(
        store.append(first), store.append(second), return_exceptions=True
    )
    winners = [result for result in results if isinstance(result, TurnRecord)]
    losers = [result for result in results if isinstance(result, TurnConflict)]
    assert len(winners) == 1
    assert len(losers) == 1
    assert losers[0].expected_seq == 0
    assert losers[0].actual_seq == 1
    assert len(await store.events_after(turn.turn_id, 0, limit=10)) == 1


async def test_the_store_does_not_interpret_the_owner() -> None:
    store, _ = make_store()
    alice = await store.open(TurnOpen(session_id=SESSION_ID, owner="alice"))
    bob = await store.open(TurnOpen(session_id=SESSION_ID, owner="bob"))
    assert alice.owner == "alice"
    assert bob.owner == "bob"
    assert alice.turn_id != bob.turn_id


async def test_a_stored_event_round_trips_through_json() -> None:
    store, _ = make_store()
    turn = await store.open(sample_open())
    await store.append(TurnAppend(turn.turn_id, 0, (event_json("a"),)))
    event = (await store.events_after(turn.turn_id, 0, limit=1))[0]
    assert json_round_trip(event, TurnEvent.from_json) == event
