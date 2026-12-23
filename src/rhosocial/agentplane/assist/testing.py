# src/rhosocial/agentplane/assist/testing.py

"""Publishable test doubles for the assist contracts.

These are protocol-level fakes: they answer with contract values and record
what they were asked, so a consumer's tests can assert on requests. They
deliberately simulate no provider's wire format -- codecs and provider
behaviour belong to llm-center, which owns that vocabulary.

``InMemorySessionStore`` is the reference ``SessionStore``: applications can
use it in tests and small deployments, and another implementation's tests can
compare it against the same port. ``InMemoryTurnStore`` is the same reference
for the resumable turn port. ``InMemoryToolProvider`` plays the same role
for the tool provider protocol: declared specs, a scripted answer per call and
a record of every call received.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from typing import TypeAlias
from uuid import UUID, uuid4

from ..errors import AgentplaneError, ValidationError
from .completion import CompletionRequest, CompletionResult
from .conversation import Message, Role, Session, TextPart
from .events import AssistantEvent, AssistantReply
from .serialization import JsonShape
from .sessions import (
    SessionAppend,
    SessionArchived,
    SessionConflict,
    SessionNotFound,
    SessionPage,
    SessionSummaryAdvance,
)
from .tool_provider import UnknownToolError
from .tools import Clock, SystemClock, ToolCall, ToolOutcome, ToolSpec
from .turns import (
    IsoInstant,
    TurnAppend,
    TurnConflict,
    TurnEvent,
    TurnFinished,
    TurnLeaseExpired,
    TurnNotFound,
    TurnOpen,
    TurnRecord,
    TurnState,
)


class ScriptExhaustedError(AgentplaneError):
    """The script had no entry left for the request it received."""

    code = "script_exhausted"


@dataclass(frozen=True)
class ScriptedEvents:
    """One scripted turn written as assistant events.

    The events are folded exactly like a live stream, so a consumer's tests
    exercise the same fold the runtime uses.
    """

    events: tuple[AssistantEvent, ...]
    finish_reason: str = "stop"

    def __post_init__(self) -> None:
        object.__setattr__(self, "events", tuple(self.events))
        if not self.finish_reason:
            raise ValueError("scripted events need a non-empty finish_reason")

    def result(self) -> CompletionResult:
        reply = AssistantReply.fold(self.events)
        return CompletionResult(
            message=Message(role=Role.ASSISTANT, parts=reply.parts),
            finish_reason=self.finish_reason,
        )


@dataclass(frozen=True)
class ScriptedErrorResult:
    """A scripted failure answered as an error result instead of raised."""

    message: str
    finish_reason: str = "error"

    def __post_init__(self) -> None:
        if not self.message:
            raise ValueError("a scripted error result needs a message")

    def result(self) -> CompletionResult:
        return CompletionResult(
            message=Message(
                role=Role.ASSISTANT,
                parts=(TextPart(id="scripted-error", text=self.message),),
            ),
            finish_reason=self.finish_reason,
        )


#: One script entry: a result, a typed event turn, an error result or an
#: exception instance to raise.
ScriptedEntry: TypeAlias = CompletionResult | ScriptedEvents | ScriptedErrorResult | BaseException


class Script:
    """An ordered script of entries plus the requests a client received.

    Shared by the sync and async clients so both tracks record identically.
    An exhausted script raises ``ScriptExhaustedError`` -- after recording the
    request that found it empty, so a test can see the offending call.
    """

    def __init__(self, entries: Iterable[ScriptedEntry]) -> None:
        self._entries: list[ScriptedEntry] = list(entries)
        self._received: list[CompletionRequest] = []

    @property
    def requests(self) -> tuple[CompletionRequest, ...]:
        """Every request received so far, in call order."""
        return tuple(self._received)

    @property
    def remaining(self) -> int:
        """How many script entries are left."""
        return len(self._entries)

    def take(self, request: CompletionRequest) -> CompletionResult:
        """Record the request and return (or raise) the next scripted entry."""
        self._received.append(request)
        if not self._entries:
            raise ScriptExhaustedError(
                f"no scripted completion left after {len(self._received)} request(s)"
            )
        entry = self._entries.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        if isinstance(entry, (ScriptedEvents, ScriptedErrorResult)):
            return entry.result()
        if isinstance(entry, CompletionResult):
            return entry
        raise TypeError(f"unsupported scripted entry {entry!r}")


class ScriptedCompletionClient:
    """A synchronous ``CompletionClient`` driven by a script."""

    def __init__(self, script: Iterable[ScriptedEntry] | Script) -> None:
        self.script = script if isinstance(script, Script) else Script(script)

    @property
    def requests(self) -> tuple[CompletionRequest, ...]:
        return self.script.requests

    @property
    def remaining(self) -> int:
        return self.script.remaining

    def complete(self, request: CompletionRequest) -> CompletionResult:
        return self.script.take(request)


class AsyncScriptedCompletionClient:
    """An asynchronous ``AsyncCompletionClient``; same methods as the sync one."""

    def __init__(self, script: Iterable[ScriptedEntry] | Script) -> None:
        self.script = script if isinstance(script, Script) else Script(script)

    @property
    def requests(self) -> tuple[CompletionRequest, ...]:
        return self.script.requests

    @property
    def remaining(self) -> int:
        return self.script.remaining

    async def complete(self, request: CompletionRequest) -> CompletionResult:
        return self.script.take(request)


@dataclass
class _SessionRecord:
    """The mutable state an in-memory store keeps for one session."""

    session: Session
    messages: list[Message] = field(default_factory=list)
    summary: str | None = None
    summarized_through: int = 0
    archived: bool = False


class InMemorySessionStore:
    """An in-process ``SessionStore`` for applications and tests.

    The rules of this implementation are the port's rules made concrete:

    - every mutation checks the revision the caller read (optimistic lock);
    - an archived session is read-only: ``get`` and ``page`` still answer,
      every mutation raises ``SessionArchived`` (checked before the revision,
      because no retry can make an archived session writable);
    - message sequence numbers are contiguous from 1 and assigned here;
    - ``owner`` is stored verbatim and never interpreted: the store has no
      caller identity, so authorisation belongs to the layer above it.

    Each coroutine checks and mutates without awaiting in between, so two
    concurrent appends at the same revision cannot both win.
    """

    def __init__(self) -> None:
        self._records: dict[UUID, _SessionRecord] = {}

    async def create(self, session: Session) -> Session:
        if not isinstance(session, Session):
            raise ValidationError(f"session store creates Sessions, got {session!r}")
        existing = self._records.get(session.id)
        if existing is not None:
            raise SessionConflict(
                session.id,
                expected_revision=session.revision,
                actual_revision=existing.session.revision,
            )
        self._records[session.id] = _SessionRecord(session=session)
        return session

    async def get(self, session_id: UUID) -> Session | None:
        record = self._records.get(session_id)
        return None if record is None else record.session

    async def page(self, session_id: UUID, *, limit: int, after_seq: int = 0) -> SessionPage | None:
        if limit <= 0:
            raise ValidationError("session page limit must be positive")
        if after_seq < 0:
            raise ValidationError("session page after_seq must not be negative")
        record = self._records.get(session_id)
        if record is None:
            return None
        remaining = [
            message
            for message in record.messages
            if message.seq is not None and message.seq > after_seq
        ]
        return SessionPage(
            session=record.session,
            messages=tuple(remaining[:limit]),
            summary=record.summary,
            summarized_through=record.summarized_through,
            has_more=len(remaining) > limit,
        )

    async def append(self, change: SessionAppend) -> SessionPage:
        record = self._record(change.session_id)
        self._ensure_writable(record)
        self._ensure_revision(record, change.expected_revision)
        appended: list[Message] = []
        for message in change.messages:
            stored = replace(message, seq=len(record.messages) + 1)
            record.messages.append(stored)
            appended.append(stored)
        record.session = replace(record.session, revision=record.session.revision + 1)
        return SessionPage(
            session=record.session,
            messages=tuple(appended),
            summary=record.summary,
            summarized_through=record.summarized_through,
        )

    async def advance_summary(self, change: SessionSummaryAdvance) -> Session:
        record = self._record(change.session_id)
        self._ensure_writable(record)
        self._ensure_revision(record, change.expected_revision)
        if change.summarized_through < record.summarized_through:
            raise ValidationError(
                "a summary cannot move back",
                details={
                    "summarized_through": record.summarized_through,
                    "requested": change.summarized_through,
                },
            )
        if change.summarized_through > len(record.messages):
            raise ValidationError(
                "summarized_through exceeds the last stored message",
                details={
                    "last_seq": len(record.messages),
                    "requested": change.summarized_through,
                },
            )
        record.summary = change.summary
        record.summarized_through = change.summarized_through
        record.session = replace(record.session, revision=record.session.revision + 1)
        return record.session

    async def archive(self, session_id: UUID, *, expected_revision: int) -> Session:
        record = self._record(session_id)
        self._ensure_writable(record)
        self._ensure_revision(record, expected_revision)
        record.archived = True
        record.session = replace(record.session, revision=record.session.revision + 1)
        return record.session

    def _record(self, session_id: UUID) -> _SessionRecord:
        record = self._records.get(session_id)
        if record is None:
            raise SessionNotFound(session_id)
        return record

    @staticmethod
    def _ensure_writable(record: _SessionRecord) -> None:
        if record.archived:
            raise SessionArchived(record.session.id)

    @staticmethod
    def _ensure_revision(record: _SessionRecord, expected: int) -> None:
        if record.session.revision != expected:
            raise SessionConflict(
                record.session.id,
                expected_revision=expected,
                actual_revision=record.session.revision,
            )


@dataclass
class _TurnRecord:
    """The mutable state an in-memory store keeps for one turn."""

    record: TurnRecord
    events: list[TurnEvent] = field(default_factory=list)


class InMemoryTurnStore:
    """An in-process ``TurnStore`` for applications and tests.

    The rules of this implementation are the port's rules made concrete:

    - ``open`` assigns a random turn id, ``running``, ``last_seq == 0`` and a
      lease of ``lease_seconds`` from the store's clock;
    - seqs are contiguous from 1: ``append`` at ``last_seq`` stores the batch,
      a verbatim replay of an already stored batch returns the record
      unchanged, and every other ``expected_seq`` raises ``TurnConflict``;
    - a terminal turn raises ``TurnFinished`` for appends, finishes and
      renewals, while reads still answer;
    - writes check the injected clock against ``lease_expires_at`` and raise
      ``TurnLeaseExpired`` once it passed; ``renew`` extends a live lease only;
    - ``expire`` marks running turns whose lease passed as ``interrupted``,
      ordered by turn id.

    Each coroutine checks and mutates without awaiting in between, so two
    concurrent appends at one seq cannot both win. ``updated_at`` follows
    content and state; a renewal moves only ``lease_expires_at``.
    """

    def __init__(self, *, clock: Clock | None = None, lease_seconds: float = 60.0) -> None:
        self._ensure_lease_seconds(lease_seconds)
        self._clock = clock if clock is not None else SystemClock()
        self._lease_seconds = lease_seconds
        self._records: dict[UUID, _TurnRecord] = {}

    async def open(self, request: TurnOpen) -> TurnRecord:
        if not isinstance(request, TurnOpen):
            raise ValidationError(f"turn store opens TurnOpen, got {request!r}")
        now = self._now()
        record = TurnRecord(
            turn_id=uuid4(),
            session_id=request.session_id,
            owner=request.owner,
            state=TurnState.RUNNING,
            started_at=now,
            updated_at=now,
            lease_expires_at=now + timedelta(seconds=self._lease_seconds),
            last_seq=0,
        )
        self._records[record.turn_id] = _TurnRecord(record=record)
        return record

    async def append(self, change: TurnAppend) -> TurnRecord:
        if not isinstance(change, TurnAppend):
            raise ValidationError(f"turn store appends TurnAppend, got {change!r}")
        held = self._held(change.turn_id)
        self._ensure_running(held)
        now = self._now()
        self._ensure_lease(held, now)
        current = held.record.last_seq
        if change.expected_seq == current:
            for offset, event in enumerate(change.events, start=1):
                held.events.append(
                    TurnEvent(
                        turn_id=change.turn_id,
                        seq=current + offset,
                        event=event,
                        at=now,
                    )
                )
            held.record = replace(
                held.record, last_seq=current + len(change.events), updated_at=now
            )
            return held.record
        if change.expected_seq < current and self._is_replay(held, change):
            return held.record
        raise TurnConflict(change.turn_id, expected_seq=change.expected_seq, actual_seq=current)

    async def record(self, turn_id: UUID) -> TurnRecord | None:
        held = self._records.get(turn_id)
        return None if held is None else held.record

    async def events_after(self, turn_id: UUID, seq: int, *, limit: int) -> tuple[TurnEvent, ...]:
        if isinstance(seq, bool) or not isinstance(seq, int) or seq < 0:
            raise ValidationError("events_after seq must not be negative")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValidationError("events_after limit must be positive")
        held = self._held(turn_id)
        return tuple(event for event in held.events if event.seq > seq)[:limit]

    async def finish(self, turn_id: UUID, state: TurnState, *, expected_seq: int) -> TurnRecord:
        held = self._held(turn_id)
        if not isinstance(state, TurnState):
            raise ValidationError(f"turn finish state must be a TurnState, got {state!r}")
        if state in (TurnState.RUNNING, TurnState.INTERRUPTED):
            raise ValidationError("turn finish takes completed, failed or cancelled")
        if held.record.state.terminal:
            if held.record.state is state:
                return held.record
            raise TurnFinished(turn_id, held.record.state)
        now = self._now()
        self._ensure_lease(held, now)
        if expected_seq != held.record.last_seq:
            raise TurnConflict(turn_id, expected_seq=expected_seq, actual_seq=held.record.last_seq)
        held.record = replace(held.record, state=state, updated_at=now)
        return held.record

    async def renew(self, turn_id: UUID, *, lease_seconds: float) -> TurnRecord:
        self._ensure_lease_seconds(lease_seconds)
        held = self._held(turn_id)
        self._ensure_running(held)
        now = self._now()
        self._ensure_lease(held, now)
        held.record = replace(held.record, lease_expires_at=now + timedelta(seconds=lease_seconds))
        return held.record

    async def expire(self, now: datetime) -> tuple[TurnRecord, ...]:
        instant = IsoInstant.normalize(now, where="turn expiry")
        changed: list[TurnRecord] = []
        for turn_id in sorted(self._records):
            held = self._records[turn_id]
            if held.record.state is TurnState.RUNNING and held.record.lease_expires_at <= instant:
                held.record = replace(held.record, state=TurnState.INTERRUPTED, updated_at=instant)
                changed.append(held.record)
        return tuple(changed)

    def _now(self) -> datetime:
        instant = self._clock.now(timezone.utc)
        if instant.tzinfo is None:
            return instant.replace(tzinfo=timezone.utc)
        return instant.astimezone(timezone.utc)

    def _held(self, turn_id: UUID) -> _TurnRecord:
        held = self._records.get(turn_id)
        if held is None:
            raise TurnNotFound(turn_id)
        return held

    @staticmethod
    def _ensure_running(held: _TurnRecord) -> None:
        if held.record.state.terminal:
            raise TurnFinished(held.record.turn_id, held.record.state)

    @staticmethod
    def _ensure_lease(held: _TurnRecord, now: datetime) -> None:
        if held.record.lease_expires_at <= now:
            raise TurnLeaseExpired(
                held.record.turn_id, lease_expires_at=held.record.lease_expires_at
            )

    @staticmethod
    def _ensure_lease_seconds(lease_seconds: float) -> None:
        if (
            isinstance(lease_seconds, bool)
            or not isinstance(lease_seconds, (int, float))
            or not math.isfinite(lease_seconds)
            or lease_seconds <= 0
        ):
            raise ValidationError("lease_seconds must be a positive finite number")

    @staticmethod
    def _is_replay(held: _TurnRecord, change: TurnAppend) -> bool:
        """Whether the batch is already stored verbatim at the same seqs."""
        start = change.expected_seq
        if start + len(change.events) > held.record.last_seq:
            return False
        for offset, event in enumerate(change.events, start=1):
            stored = held.events[start + offset - 1]
            if stored.seq != start + offset:
                return False
            if JsonShape.canonical(stored.event) != JsonShape.canonical(event):
                return False
        return True


#: One scripted tool answer: an outcome to return or an exception to raise.
ToolScriptEntry: TypeAlias = ToolOutcome | BaseException


class ToolScript:
    """An ordered script of tool answers plus the calls received.

    An entry is either a ``ToolOutcome`` to return or an exception to raise;
    an exhausted script raises ``ScriptExhaustedError`` -- after recording the
    call that found it empty, so a test can see the offending call.
    """

    def __init__(self, entries: Iterable[ToolScriptEntry]) -> None:
        self._entries: list[ToolScriptEntry] = list(entries)
        self._calls: list[ToolCall] = []

    @property
    def calls(self) -> tuple[ToolCall, ...]:
        """Every call received so far, in call order."""
        return tuple(self._calls)

    @property
    def remaining(self) -> int:
        """How many script entries are left."""
        return len(self._entries)

    def take(self, call: ToolCall) -> ToolOutcome:
        """Record the call and return (or raise) the next scripted entry."""
        self._calls.append(call)
        if not self._entries:
            raise ScriptExhaustedError(
                f"no scripted tool outcome left after {len(self._calls)} call(s)"
            )
        entry = self._entries.pop(0)
        if isinstance(entry, BaseException):
            raise entry
        return entry


class DeclaredToolProvider:
    """Declared specs and a shared script for the in-memory providers.

    A call for a tool this provider did not declare is refused with
    ``UnknownToolError``: a provider answers only its own tools, and the
    routing set is what guarantees it is only ever asked those.
    """

    def __init__(
        self,
        specs: Iterable[ToolSpec],
        script: Iterable[ToolScriptEntry] | ToolScript = (),
    ) -> None:
        declared = tuple(specs)
        names: set[str] = set()
        for spec in declared:
            if not isinstance(spec, ToolSpec):
                raise ValidationError(f"in-memory tool provider declares {spec!r}, not a ToolSpec")
            if spec.name in names:
                raise ValidationError(f"in-memory tool provider declares {spec.name!r} twice")
            names.add(spec.name)
        self._specs = declared
        self._names = frozenset(names)
        self.script = script if isinstance(script, ToolScript) else ToolScript(script)

    def specs(self) -> tuple[ToolSpec, ...]:
        return self._specs

    @property
    def calls(self) -> tuple[ToolCall, ...]:
        """Every call received so far, in call order."""
        return self.script.calls

    @property
    def remaining(self) -> int:
        """How many scripted answers are left."""
        return self.script.remaining

    def take(self, call: ToolCall) -> ToolOutcome:
        """Record the call and answer it from the script."""
        if call.name not in self._names:
            raise UnknownToolError(call.name)
        return self.script.take(call)


class InMemoryToolProvider(DeclaredToolProvider):
    """A synchronous ``ToolProvider`` for applications and tests."""

    def execute(self, call: ToolCall) -> ToolOutcome:
        return self.take(call)


class AsyncInMemoryToolProvider(DeclaredToolProvider):
    """An asynchronous ``ToolProvider``; same methods as the sync one."""

    async def execute(self, call: ToolCall) -> ToolOutcome:
        return self.take(call)
