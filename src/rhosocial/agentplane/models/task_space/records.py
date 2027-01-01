# src/rhosocial/agentplane/task_space_storage/records.py
# mypy: disable-error-code="misc"

"""Record twins for the task-manager tables.

The queue lives in two tables: one row per run (``task_run_queue``) and one row
per applied migration (``task_queue_migrations``). Each table has a synchronous
and an asynchronous record class over the same table name; the field
declarations live once in a track-neutral mixin, so the two tracks can never
drift apart in what they persist. Neither twin imports the other.

Stored timestamps follow this family's convention: naive UTC in the column,
aware UTC at the edge. :class:`QueueTimes` is the only place that converts.

The twins carry the deployment's schema target: ``schema_name()`` reads the
active :class:`~.placement.TaskQueueSchemaScope` and resolves it through
:class:`~.placement.TaskQueueSchemaPlacement`, so queries qualify the queue
tables in an application schema. With no scope bound it returns ``None`` and
ActiveRecord resolves through the connection's ``default_schema``; on a dialect
without a schema namespace (SQLite) it answers ``None`` as well.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, ClassVar

from rhosocial.activerecord.backend.expression.types import DateTimeType, TextType, VarCharType
from rhosocial.activerecord.base import (
    FieldProxy,
    IdentityAttribute,
    UseColumnAttributes,
    UseSqlType,
)
from rhosocial.activerecord.model import ActiveRecord, AsyncActiveRecord

from .placement import TaskQueueSchemaPlacement, TaskQueueSchemaScope

#: ``run_id`` is a UUID in text form; every backend stores it as VARCHAR(36).
RUN_ID_LENGTH = 36
#: Owner names, worker names and lease tokens.
NAME_LENGTH = 200
TOKEN_LENGTH = 64
STATE_LENGTH = 16
#: The failure text one attempt leaves behind.
ERROR_LENGTH = 1000


class QueueTimes:
    """The one place stored timestamps become aware and aware ones become stored.

    Every stored instant is truncated to milliseconds: the queue tables
    declare ``created_at`` / ``updated_at`` / ``available_at`` with millisecond
    precision, and a claim writes the same instant into ``claimed_at`` and
    ``updated_at`` in one row. A database that keeps more precision in one
    column than the other would otherwise read back a lease claimed a few
    microseconds after the update that granted it, which the entry model
    refuses.
    """

    #: The precision the queue tables keep, in fractional-second digits.
    STAMP_PRECISION = 3

    @classmethod
    def stored(cls, moment: datetime) -> datetime:
        """Aware UTC in, naive UTC out at the queue tables' millisecond precision."""
        utc = moment.astimezone(timezone.utc)
        step = 10 ** (6 - cls.STAMP_PRECISION)
        return utc.replace(tzinfo=None, microsecond=(utc.microsecond // step) * step)

    @staticmethod
    def parsed(moment: datetime | None) -> datetime | None:
        """Naive UTC in (or ``None``), aware UTC out."""
        if moment is None:
            return None
        if moment.tzinfo is None:
            return moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(timezone.utc)


class _QueueEntryFields:
    """One run's scheduling state: priority, retry budget, lease and outcome.

    ``worker_id``, ``lease_token``, ``claimed_at`` and ``lease_until`` are
    empty/NULL for an entry that no worker holds; a claimed entry carries all
    four. ``attempts`` counts claims already granted.
    """

    run_id: Annotated[str, UseSqlType(VarCharType(length=RUN_ID_LENGTH))] = ""
    agent_id: Annotated[str, UseSqlType(VarCharType(length=NAME_LENGTH))] = ""
    state: Annotated[str, UseSqlType(VarCharType(length=STATE_LENGTH))] = "queued"
    priority: int = 0
    attempts: int = 0
    max_attempts: int = 3
    available_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None
    worker_id: Annotated[str, UseSqlType(VarCharType(length=NAME_LENGTH))] = ""
    lease_token: Annotated[str, UseSqlType(VarCharType(length=TOKEN_LENGTH))] = ""
    claimed_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None
    lease_until: Annotated[datetime | None, UseSqlType(DateTimeType())] = None
    last_error: Annotated[str, UseSqlType(VarCharType(length=ERROR_LENGTH))] = ""
    #: The application's own run fields, as the canonical JSON text of
    #: ``TaskRunAnnotations``. Opaque to the storage layer: it is copied, never
    #: read, and an entry that predates the column holds ``{}``.
    annotations: Annotated[str, UseSqlType(TextType())] = "{}"
    created_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None
    updated_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None
    finished_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None


class _MigrationFields:
    """One applied migration: the history table is the source of truth."""

    version: int = 0
    name: Annotated[str, UseSqlType(VarCharType(length=200))] = ""
    applied_at: Annotated[datetime | None, UseSqlType(DateTimeType())] = None


class _QueueSchemaFields:
    """The schema target every queue record twin carries.

    Precedes the model base in each class's bases so this ``schema_name()`` is
    the one ActiveRecord resolves. The target comes from the active
    :class:`~.placement.TaskQueueSchemaScope`; with no scope (or on a dialect
    with no schema namespace) it answers ``None`` and ActiveRecord falls back
    to the connection's ``default_schema`` resolution.
    """

    @classmethod
    def schema_name(cls) -> str | None:
        """The schema this record's table lives in, as its backend spells it."""
        return TaskQueueSchemaPlacement.declared(cls, TaskQueueSchemaScope.current())


class TaskRunQueueRecord(_QueueSchemaFields, _QueueEntryFields, ActiveRecord):
    """One queue entry, synchronous twin."""

    __table_name__ = "task_run_queue"
    __primary_key__ = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: Annotated[int | None, UseColumnAttributes(IdentityAttribute(generation="BY DEFAULT"))] = (
        None
    )

    @classmethod
    def table_name(cls) -> str:
        return cls.__table_name__


class TaskQueueMigrationRecord(_QueueSchemaFields, _MigrationFields, ActiveRecord):
    """One applied migration, synchronous twin."""

    __table_name__ = "task_queue_migrations"
    __primary_key__ = "version"

    c: ClassVar[FieldProxy] = FieldProxy()

    @classmethod
    def table_name(cls) -> str:
        return cls.__table_name__


class AsyncTaskRunQueueRecord(_QueueSchemaFields, _QueueEntryFields, AsyncActiveRecord):
    """One queue entry, asynchronous twin."""

    __table_name__ = "task_run_queue"
    __primary_key__ = "id"

    c: ClassVar[FieldProxy] = FieldProxy()

    id: Annotated[int | None, UseColumnAttributes(IdentityAttribute(generation="BY DEFAULT"))] = (
        None
    )

    @classmethod
    def table_name(cls) -> str:
        return cls.__table_name__


class AsyncTaskQueueMigrationRecord(_QueueSchemaFields, _MigrationFields, AsyncActiveRecord):
    """One applied migration, asynchronous twin."""

    __table_name__ = "task_queue_migrations"
    __primary_key__ = "version"

    c: ClassVar[FieldProxy] = FieldProxy()

    @classmethod
    def table_name(cls) -> str:
        return cls.__table_name__


#: The synchronous twins, in declaration order.
QUEUE_MODELS: tuple[Any, ...] = (TaskRunQueueRecord, TaskQueueMigrationRecord)
#: The asynchronous twins, in the same table order.
ASYNC_QUEUE_MODELS: tuple[Any, ...] = (AsyncTaskRunQueueRecord, AsyncTaskQueueMigrationRecord)

__all__ = [
    "ASYNC_QUEUE_MODELS",
    "ERROR_LENGTH",
    "NAME_LENGTH",
    "QUEUE_MODELS",
    "RUN_ID_LENGTH",
    "STATE_LENGTH",
    "TOKEN_LENGTH",
    "AsyncTaskQueueMigrationRecord",
    "AsyncTaskRunQueueRecord",
    "QueueTimes",
    "TaskQueueMigrationRecord",
    "TaskRunQueueRecord",
]
