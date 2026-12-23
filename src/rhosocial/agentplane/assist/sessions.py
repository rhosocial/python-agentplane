# src/rhosocial/agentplane/assist/sessions.py

"""The session persistence port and its view models.

A session store is an application plugin: it persists sessions, their
messages and their running summary behind one asynchronous port. The port
defines no identity policy -- ``Session.owner`` is stored verbatim and
authorisation belongs to the layer that calls the store -- and every mutation
is guarded by the revision the caller read, so two writers cannot silently
overwrite each other.

The views are frozen values: ``SessionPage`` is a read-only window of one
session, while ``SessionAppend`` and ``SessionSummaryAdvance`` are the two
mutations besides create and archive. The errors are semantic (not found,
archived, conflict), never transport-specific; a shell maps their ``code`` to
its own wire meaning.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar, Protocol, runtime_checkable
from uuid import UUID

from ..errors import NotFound, StateConflict, ValidationError
from .conversation import Message, Session
from .serialization import SCHEMA_VERSION, JsonShape


class SessionNotFound(NotFound):  # noqa: N818 - the semantic name is the contract
    """The session id is unknown to this store."""

    code = "session_not_found"

    def __init__(self, session_id: UUID) -> None:
        super().__init__(
            f"session {session_id} does not exist",
            details={"session_id": str(session_id)},
        )
        self.session_id = session_id


class SessionArchived(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The session is archived: reads still answer, every write is refused."""

    code = "session_archived"

    def __init__(self, session_id: UUID) -> None:
        super().__init__(
            f"session {session_id} is archived and read-only",
            details={"session_id": str(session_id)},
        )
        self.session_id = session_id


class SessionConflict(StateConflict):  # noqa: N818 - the semantic name is the contract
    """The revision the caller read is no longer the stored one.

    ``expected_revision`` is what the caller saw, ``actual_revision`` what the
    store holds now. The caller re-reads the session and retries; nothing was
    written.
    """

    code = "session_conflict"

    def __init__(self, session_id: UUID, *, expected_revision: int, actual_revision: int) -> None:
        super().__init__(
            f"session {session_id} is at revision {actual_revision}, "
            f"not the expected {expected_revision}",
            details={
                "session_id": str(session_id),
                "expected_revision": expected_revision,
                "actual_revision": actual_revision,
            },
        )
        self.session_id = session_id
        self.expected_revision = expected_revision
        self.actual_revision = actual_revision


@dataclass(frozen=True)
class SessionPage:
    """A read-only window of one session: its snapshot, summary and messages.

    ``messages`` are ordered by their stored ``seq`` and every one carries it;
    the window starts after the ``after_seq`` the caller passed to
    :meth:`SessionStore.page`. ``has_more`` says whether the store holds
    further messages beyond this window. ``revision`` is the snapshot's
    revision, which the caller passes back as ``expected_revision``.
    """

    session: Session
    messages: tuple[Message, ...] = ()
    summary: str | None = None
    summarized_through: int = 0
    has_more: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.session, Session):
            raise ValidationError(f"session page needs a Session, got {self.session!r}")
        messages = tuple(self.messages)
        previous = 0
        for message in messages:
            if not isinstance(message, Message):
                raise ValidationError(f"session page messages must be Message, got {message!r}")
            seq = message.seq
            if seq is None:
                raise ValidationError("session page messages must carry their seq")
            if seq <= previous:
                raise ValidationError("session page messages must be ordered by increasing seq")
            previous = seq
        object.__setattr__(self, "messages", messages)
        if self.summary is not None and (not isinstance(self.summary, str) or not self.summary):
            raise ValidationError("session page summary must be non-empty text or None")
        if self.summarized_through < 0:
            raise ValidationError("session page summarized_through must not be negative")
        if not isinstance(self.has_more, bool):
            raise ValidationError("session page has_more must be a boolean")

    @property
    def revision(self) -> int:
        """The revision of the session snapshot this page was read at."""
        return self.session.revision

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session": self.session.to_json(),
            "messages": [message.to_json() for message in self.messages],
            "summary": self.summary,
            "summarized_through": self.summarized_through,
            "has_more": self.has_more,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SessionPage:
        where = "session page"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "session",
                "messages",
                "summary",
                "summarized_through",
                "has_more",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            session=Session.from_json(
                JsonShape.object(payload.get("session"), where=f"{where}.session")
            ),
            messages=tuple(
                Message.from_json(item)
                for item in JsonShape.items(payload, "messages", where=where)
            ),
            summary=JsonShape.optional_text(payload, "summary", where=where),
            summarized_through=JsonShape.integer(payload, "summarized_through", where=where),
            has_more=JsonShape.boolean(payload, "has_more", where=where),
        )


@dataclass(frozen=True)
class SessionAppend:
    """One append command: the session, the revision read, the new messages.

    The store assigns each message its ``seq``, so the messages here must not
    carry one. The batch is bounded (:data:`MAX_MESSAGES`) because a store
    writes one transaction, not an unbounded stream.
    """

    session_id: UUID
    expected_revision: int
    messages: tuple[Message, ...]

    #: The largest batch one append command carries.
    MAX_MESSAGES: ClassVar[int] = 100

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, UUID):
            raise ValidationError("session append needs a UUID session_id")
        if self.expected_revision < 0:
            raise ValidationError("session append expected_revision must not be negative")
        messages = tuple(self.messages)
        if not messages:
            raise ValidationError("session append needs at least one message")
        if len(messages) > SessionAppend.MAX_MESSAGES:
            raise ValidationError(
                f"session append is bounded to {SessionAppend.MAX_MESSAGES} messages"
            )
        for message in messages:
            if not isinstance(message, Message):
                raise ValidationError(f"session append messages must be Message, got {message!r}")
            if message.seq is not None:
                raise ValidationError(
                    "session append messages must not carry a seq; the store assigns it"
                )
        object.__setattr__(self, "messages", messages)

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": str(self.session_id),
            "expected_revision": self.expected_revision,
            "messages": [message.to_json() for message in self.messages],
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SessionAppend:
        where = "session append"
        payload = JsonShape.fields(
            data,
            {"schema_version", "session_id", "expected_revision", "messages"},
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            session_id=JsonShape.uuid(payload, "session_id", where=where),
            expected_revision=JsonShape.integer(payload, "expected_revision", where=where),
            messages=tuple(
                Message.from_json(item)
                for item in JsonShape.items(payload, "messages", where=where)
            ),
        )


@dataclass(frozen=True)
class SessionSummaryAdvance:
    """One summary command: move the running summary up to a message seq.

    ``summarized_through`` never moves back: a store refuses a value below the
    one it already holds. The summary covers messages ``1..summarized_through``
    and must not point past the last stored message.
    """

    session_id: UUID
    expected_revision: int
    summary: str
    summarized_through: int

    def __post_init__(self) -> None:
        if not isinstance(self.session_id, UUID):
            raise ValidationError("session summary advance needs a UUID session_id")
        if self.expected_revision < 0:
            raise ValidationError("session summary advance expected_revision is negative")
        if not isinstance(self.summary, str) or not self.summary:
            raise ValidationError("session summary must be non-empty text")
        if self.summarized_through < 0:
            raise ValidationError("session summary summarized_through must not be negative")

    def to_json(self) -> dict[str, Any]:
        return {
            "schema_version": SCHEMA_VERSION,
            "session_id": str(self.session_id),
            "expected_revision": self.expected_revision,
            "summary": self.summary,
            "summarized_through": self.summarized_through,
        }

    @classmethod
    def from_json(cls, data: Mapping[str, Any]) -> SessionSummaryAdvance:
        where = "session summary advance"
        payload = JsonShape.fields(
            data,
            {
                "schema_version",
                "session_id",
                "expected_revision",
                "summary",
                "summarized_through",
            },
            where=where,
        )
        JsonShape.version(payload, where=where)
        return cls(
            session_id=JsonShape.uuid(payload, "session_id", where=where),
            expected_revision=JsonShape.integer(payload, "expected_revision", where=where),
            summary=JsonShape.text(payload, "summary", where=where),
            summarized_through=JsonShape.integer(payload, "summarized_through", where=where),
        )


@runtime_checkable
class SessionStore(Protocol):
    """Persistence of sessions, their messages and their running summary.

    The application implements this port (a database, a file, a remote
    service); ``assist.testing.InMemorySessionStore`` is the reusable
    in-process implementation. The rules every implementation keeps:

    - every mutation takes the revision the caller read and raises
      :class:`SessionConflict` when the stored revision moved on;
    - an archived session is read-only: ``get`` and ``page`` still answer,
      every mutation raises :class:`SessionArchived`;
    - message sequence numbers are contiguous from 1 and assigned by the
      store;
    - ``owner`` is stored verbatim: the port enforces no identity policy.

    ``append`` returns the page of the messages it just stored (now carrying
    their seq), not the whole session history. ``page`` returns ``None`` for
    an unknown session, while the mutations raise :class:`SessionNotFound`.
    """

    async def create(self, session: Session) -> Session: ...

    async def get(self, session_id: UUID) -> Session | None: ...

    async def page(
        self, session_id: UUID, *, limit: int, after_seq: int = 0
    ) -> SessionPage | None: ...

    async def append(self, change: SessionAppend) -> SessionPage: ...

    async def advance_summary(self, change: SessionSummaryAdvance) -> Session: ...

    async def archive(self, session_id: UUID, *, expected_revision: int) -> Session: ...
