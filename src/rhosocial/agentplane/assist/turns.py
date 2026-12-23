# src/rhosocial/agentplane/assist/turns.py

"""The resumable turn contract: stored events, turn records and the port.

A turn is one assistant run owned by an executor that outlives the connection
that started it. The run's events are persisted one by one with a contiguous
``seq``, so a client that lost the stream resumes from ``Last-Event-ID`` --
the last seq it saw -- by reading what follows. The executor holds a lease on
the turn and renews it while working; when the lease lapses the store marks the
turn ``interrupted`` instead of letting a second executor append to a turn
nobody owns.

This module is the contract only: frozen value objects and the asynchronous
``TurnStore`` port. The executor (worker), the SSE endpoint and the database
belong to the application; ``assist.testing.InMemoryTurnStore`` is the
reference implementation.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import Enum
from typing import Any, ClassVar, Protocol, runtime_checkable
from uuid import UUID

from ..errors import NotFound, StateConflict, ValidationError
from .serialization import SCHEMA_VERSION, JsonShape

__all__ = [
    "IsoInstant",
    "TurnAppend",
    "TurnConflict",
    "TurnEvent",
    "TurnFinished",
    "TurnLeaseExpired",
    "TurnNotFound",
    "TurnOpen",
    "TurnRecord",
    "TurnState",
    "TurnStore",
]


class TurnState(str, Enum):
    """The lifecycle of one turn.

    ``RUNNING`` is the only state that accepts events. ``COMPLETED``,
    ``FAILED`` and ``CANCELLED`` are decided by the executor through
    :meth:`TurnStore.finish`; ``INTERRUPTED`` is decided by the store's
    :meth:`TurnStore.expire` when the lease lapsed, because a worker that
    vanished cannot report its own death.
    """

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"

    @property
    def terminal(self) -> bool:
        """Whether the turn accepts no further events."""
        return self is not TurnState.RUNNING


class IsoInstant:
    """Static rules for the instants the turn contracts carry.

    Instants are timezone-aware and normalized to UTC on the way in, so two
    spellings of the same moment compare equal; the JSON form is ISO 8601
    text.
    """

    @staticmethod
    def normalize(value: object, *, where: str) -> datetime:
        """Require a timezone-aware datetime and return it in UTC."""
        if not isinstance(value, datetime):
            raise ValidationError(f"{where} must be a datetime")
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValidationError(f"{where} must be timezone-aware")
        return value.astimezone(timezone.utc)

    @staticmethod
    def encode(value: datetime) -> str:
        """The ISO 8601 JSON form of an instant."""
        return value.astimezone(timezone.utc).isoformat()

    @staticmethod
    def parse(data: Mapping[str, Any], key: str, *, where: str) -> datetime:
        """Read one ISO 8601 field and return the instant in UTC."""
        text = JsonShape.text(data, key, where=where)
        normalized = text[:-1] + "+00:00" if text.endswith("Z") else text
        try:
            parsed = datetime.fromisoformat(normalized)
        except ValueError as exc:
            raise ValueError(f"{where}.{key} is not an ISO 8601 instant: {text!r}") from exc
        return IsoInstant.normalize(parsed, where=f"{where}.{key}")


class TurnNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """The turn id is unknown to this store."""

    code = "turn_not_found"

    def __init__(self, turn_id: UUID) -> None:
        super().__init__(f"turn {turn_id} does not exist", details={"turn_id": str(turn_id)})
        self.turn_id = turn_id


class TurnFinished(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The turn already ended: it accepts no further events."""

    code = "turn_finished"

    def __init__(self, turn_id: UUID, state: TurnState) -> None:
        super().__init__(
            f"turn {turn_id} already ended as {state.value}",
            details={"turn_id": str(turn_id), "state": state.value},
        )
        self.turn_id = turn_id
        self.state = state


class TurnConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """``expected_seq`` is not the store's last seq.

    ``expected_seq`` is what the caller had seen, ``actual_seq`` what the
    store holds now. The caller re-reads the turn and retries; nothing was
    written.
    """

    code = "turn_conflict"

    def __init__(self, turn_id: UUID, *, expected_seq: int, actual_seq: int) -> None:
        super().__init__(
            f"turn {turn_id} is at seq {actual_seq}, not the expected {expected_seq}",
            details={
                "turn_id": str(turn_id),
                "expected_seq": expected_seq,
                "actual_seq": actual_seq,
            },
        )
        self.turn_id = turn_id
        self.expected_seq = expected_seq
        self.actual_seq = actual_seq


class TurnLeaseExpired(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The executor's lease lapsed: another owner may have taken over."""

    code = "turn_lease_expired"

    def __init__(self, turn_id: UUID, *, lease_expires_at: datetime) -> None:
        super().__init__(
            f"turn {turn_id} lease expired at {IsoInstant.encode(lease_expires_at)}",
            details={
                "turn_id": str(turn_id),
                "lease_expires_at": IsoInstant.encode(lease_expires_at),
            },
        )
        self.turn_id = turn_id
        self.lease_expires_at = lease_expires_at


@dataclass(frozen=True)
class TurnEvent:
    """One stored assistant event.

    ``event`` is the JSON form of an :class:`~.events.AssistantEvent` -- the
    store keeps it as data rather than re-parsing the event union, so a new
    event kind stays readable by an old store. ``seq`` is the turn's position,
    contiguous from 1.
    """

    turn_id: UUID
    seq: int
    event: Mapping[str, Any]
    at: datetime

    #: The largest canonical JSON form one event may have.
    MAX_EVENT_CHARS: ClassVar[int] = 65_536

    def __post_init__(self) -> None:
        if not isinstance(self.turn_id, UUID):
            raise ValidationError("turn event turn_id must be a UUID")
        if isinstance(self.seq, bool) or not isinstance(self.seq, int) or self.seq < 1:
            raise ValidationError("turn event seq must be a positive integer")
        object.__setattr__(self, "event", self.event_json(self.event, where="turn event"))
        object.__setattr__(self, "at", IsoInstant.normalize(self.at, where="turn event at"))

    @staticmethod
    def event_json(value: object, *, where: str) -> dict[str, Any]:
        """Validate the bounded JSON form of one assistant event."""
        data = JsonShape.native(value, where=f"{where}.event")
        if not isinstance(data, dict):
            raise ValidationError(f"{where}.event must be a JSON object")
        kind = data.get("kind")
        if not isinstance(kind, str) or not kind:
            raise ValidationError(f"{where}.event must carry a non-empty kind")
        size = len(JsonShape.canonical(data))
        if size > TurnEvent.MAX_EVENT_CHARS:
            raise ValidationError(
                f"{where}.event is {size} characters, bounded to {TurnEvent.MAX_EVENT_CHARS}"
            )
        return data

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "turn_id": str(self.turn_id),
            "seq": self.seq,
            "event": JsonShape.native(self.event, where="turn event.event"),
            "at": IsoInstant.encode(self.at),
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnEvent:
        where = "turn event"
        payload = JsonShape.fields(
            data, {"schema_version", "turn_id", "seq", "event", "at"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            turn_id=JsonShape.uuid(payload, "turn_id", where=where),
            seq=JsonShape.integer(payload, "seq", where=where),
            event=JsonShape.object(payload.get("event"), where=f"{where}.event"),
            at=IsoInstant.parse(payload, "at", where=where),
        )


@dataclass(frozen=True)
class TurnRecord:
    """The stored state of one turn.

    ``owner`` is the executor's opaque identity, stored verbatim (the port
    enforces no identity policy). ``last_seq`` is the seq of the last stored
    event, 0 before the first. ``updated_at`` follows the turn's content and
    state, not its lease: a renewal moves ``lease_expires_at`` only.
    """

    turn_id: UUID
    session_id: UUID
    owner: str
    state: TurnState
    started_at: datetime
    updated_at: datetime
    lease_expires_at: datetime
    last_seq: int = 0

    def __post_init__(self) -> None:
        if not isinstance(self.turn_id, UUID):
            raise ValidationError("turn record turn_id must be a UUID")
        if not isinstance(self.session_id, UUID):
            raise ValidationError("turn record session_id must be a UUID")
        if not isinstance(self.owner, str) or not self.owner:
            raise ValidationError("turn record owner must be non-empty text")
        if not isinstance(self.state, TurnState):
            raise ValidationError(f"turn record state must be a TurnState, got {self.state!r}")
        started = IsoInstant.normalize(self.started_at, where="turn record started_at")
        updated = IsoInstant.normalize(self.updated_at, where="turn record updated_at")
        lease = IsoInstant.normalize(self.lease_expires_at, where="turn record lease_expires_at")
        if started > updated:
            raise ValidationError("turn record updated_at must not precede started_at")
        if isinstance(self.last_seq, bool) or not isinstance(self.last_seq, int):
            raise ValidationError("turn record last_seq must be an integer")
        if self.last_seq < 0:
            raise ValidationError("turn record last_seq must not be negative")
        object.__setattr__(self, "started_at", started)
        object.__setattr__(self, "updated_at", updated)
        object.__setattr__(self, "lease_expires_at", lease)

    @property
    def finished(self) -> bool:
        """Whether the turn accepts no further events."""
        return self.state.terminal

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "turn_id": str(self.turn_id),
            "session_id": str(self.session_id),
            "owner": self.owner,
            "state": self.state.value,
            "started_at": IsoInstant.encode(self.started_at),
            "updated_at": IsoInstant.encode(self.updated_at),
            "lease_expires_at": IsoInstant.encode(self.lease_expires_at),
            "last_seq": self.last_seq,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnRecord:
        where = "turn record"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "turn_id",
                "session_id",
                "owner",
                "state",
                "started_at",
                "updated_at",
                "lease_expires_at",
                "last_seq",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            turn_id=JsonShape.uuid(payload, "turn_id", where=where),
            session_id=JsonShape.uuid(payload, "session_id", where=where),
            owner=JsonShape.text(payload, "owner", where=where),
            state=TurnState(JsonShape.text(payload, "state", where=where)),
            started_at=IsoInstant.parse(payload, "started_at", where=where),
            updated_at=IsoInstant.parse(payload, "updated_at", where=where),
            lease_expires_at=IsoInstant.parse(payload, "lease_expires_at", where=where),
            last_seq=JsonShape.integer(payload, "last_seq", where=where),
        )


@dataclass(frozen=True)
class TurnOpen:
    """The command that starts a turn: its session and its executor.

    The store assigns the turn id, the initial ``running`` state, the lease and
    ``last_seq == 0``; the caller only names the session and the opaque owner.
    """

    session_id: UUID
    owner: str

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, UUID):
            raise ValidationError("turn open session_id must be a UUID")
        if not isinstance(self.owner, str) or not self.owner:
            raise ValidationError("turn open owner must be non-empty text")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": str(self.session_id),
            "owner": self.owner,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnOpen:
        where = "turn open"
        payload = JsonShape.fields(data, {"schema_version", "session_id", "owner"}, where=where)
        JsonShape.version(payload, where=where)
        return cls(
            session_id=JsonShape.uuid(payload, "session_id", where=where),
            owner=JsonShape.text(payload, "owner", where=where),
        )


@dataclass(frozen=True)
class TurnAppend:
    """One append command: the turn, the seq read, the new events.

    The store assigns each event its ``seq``, so ``events`` are only the JSON
    forms of the assistant events. The batch is bounded
    (:data:`MAX_EVENTS`) because a store writes one transaction, not an
    unbounded stream.
    """

    turn_id: UUID
    expected_seq: int
    events: tuple[Mapping[str, Any], ...]

    #: The largest batch one append command carries.
    MAX_EVENTS: ClassVar[int] = 100

    def __post_init__(self) -> None:
        if not isinstance(self.turn_id, UUID):
            raise ValidationError("turn append turn_id must be a UUID")
        if (
            isinstance(self.expected_seq, bool)
            or not isinstance(self.expected_seq, int)
            or self.expected_seq < 0
        ):
            raise ValidationError("turn append expected_seq must not be negative")
        events = tuple(self.events)
        if not events:
            raise ValidationError("turn append needs at least one event")
        if len(events) > TurnAppend.MAX_EVENTS:
            raise ValidationError(f"turn append is bounded to {TurnAppend.MAX_EVENTS} events")
        object.__setattr__(
            self,
            "events",
            tuple(TurnEvent.event_json(event, where="turn append") for event in events),
        )

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "turn_id": str(self.turn_id),
            "expected_seq": self.expected_seq,
            "events": [
                JsonShape.native(event, where="turn append.events") for event in self.events
            ],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> TurnAppend:
        where = "turn append"
        payload = JsonShape.fields(
            data, {"schema_version", "turn_id", "expected_seq", "events"}, where=where
        )
        JsonShape.version(payload, where=where)
        return cls(
            turn_id=JsonShape.uuid(payload, "turn_id", where=where),
            expected_seq=JsonShape.integer(payload, "expected_seq", where=where),
            events=JsonShape.items(payload, "events", where=where),
        )


@runtime_checkable
class TurnStore(Protocol):
    """Persistence of turns and their event streams.

    The application implements this port (a database, a file, a remote
    service); ``assist.testing.InMemoryTurnStore`` is the reusable in-process
    implementation. The rules every implementation keeps:

    - ``open`` creates a running turn with ``last_seq == 0`` and a fresh lease;
      the store assigns the turn id.
    - ``append`` is the only way events enter: seqs are contiguous from 1, the
      caller's ``expected_seq`` is the last seq it has seen, and the batch is
      bounded. A batch already stored verbatim (same event JSON at the same
      seqs) is a replay: it returns the current record and stores nothing.
      Any other mismatch is :class:`TurnConflict`.
    - a terminal turn accepts no appends (:class:`TurnFinished`) while
      ``record`` and ``events_after`` still answer -- replaying a finished
      turn is the point.
    - appends, finishes and renewals require a live lease
      (:class:`TurnLeaseExpired`); a renewal never resurrects an expired
      lease.
    - ``finish`` is terminal-idempotent: finishing an already finished turn
      with the same state returns the record; another state is
      :class:`TurnFinished`.
    - ``expire`` is the reaper: it marks running turns whose lease passed as
      ``interrupted`` and returns them.
    - ``events_after`` is the resume read: a client passes the last seq it
      received (SSE ``Last-Event-ID``) and gets the following events, in
      order, at most ``limit``.
    - ``owner`` is stored verbatim: the port enforces no identity policy.
    """

    async def open(self, request: TurnOpen) -> TurnRecord: ...

    async def append(self, change: TurnAppend) -> TurnRecord: ...

    async def record(self, turn_id: UUID) -> TurnRecord | None: ...

    async def events_after(
        self, turn_id: UUID, seq: int, *, limit: int
    ) -> tuple[TurnEvent, ...]: ...

    async def finish(self, turn_id: UUID, state: TurnState, *, expected_seq: int) -> TurnRecord: ...

    async def renew(self, turn_id: UUID, *, lease_seconds: float) -> TurnRecord: ...

    async def expire(self, now: datetime) -> tuple[TurnRecord, ...]: ...
