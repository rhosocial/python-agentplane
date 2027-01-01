# src/rhosocial/agentplane/models/task_space/placement.py

"""Where the task-manager tables live, declared once per schema target.

The queue tables belong to the deployment that hosts them, not to the
framework: an application whose operational tables live in its own PostgreSQL
schema (``nlq``, for one) places ``task_run_queue`` and
``task_queue_migrations`` in that same schema. :class:`TaskQueueSchemaPlacement`
is the one place that decides how a requested schema is spelled:

* a dialect that accepts a schema qualifier (PostgreSQL) qualifies every table,
  index, drop and alter through the typed ``schema_name=`` slot of
  :class:`Table` / :class:`Index` -- never by gluing text onto a name;
* a dialect with no schema namespace (SQLite, the local test substrate) answers
  ``None`` so object names stay unqualified instead of being spelled with a
  level that engine rejects.

The record twins answer :meth:`schema_name` through
:class:`TaskQueueSchemaScope`, a context variable a storage module or a
migration run binds around its work. With no scope bound they return ``None``
and ActiveRecord falls back to the connection's ``default_schema``; on a
dialect without namespaces the declared schema is suppressed even inside a
bound scope. That keeps one placement rule for records, DDL and migrations.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, ClassVar

from rhosocial.activerecord.backend.errors import DatabaseError
from rhosocial.activerecord.backend.expression.objects import Index as IndexObject
from rhosocial.activerecord.backend.expression.objects import Table


class TaskQueueSchemaPlacement:
    """The schema target of the queue tables and how one dialect spells it.

    A value object: it holds no connection and renders no statement of its own.
    """

    @classmethod
    def qualified_for(cls, dialect: Any, schema: str | None) -> str | None:
        """The schema to qualify object names with on *dialect*, or ``None``.

        ``None`` is returned when no schema was requested or the engine has no
        schema namespace to qualify with (SQLite), so a name stays unqualified
        rather than being spelled with a level that engine would reject.
        """
        if schema is None or not schema.strip():
            return None
        supports = getattr(dialect, "supports_schema_qualification", None)
        if callable(supports) and not supports():
            return None
        return schema

    @classmethod
    def table(cls, dialect: Any, name: str, *, schema: str | None = None) -> Table:
        """One queue table, placed in *schema* through the typed slot."""
        return Table(dialect, name, schema_name=cls.qualified_for(dialect, schema))

    @classmethod
    def index(cls, dialect: Any, name: str, *, schema: str | None = None) -> IndexObject:
        """One queue index, placed in *schema* through the typed slot.

        Whether ``CREATE INDEX`` writes the qualifier is the dialect formatter's
        decision (an index is created in its table's schema); the declaration
        still states where the index lives for drop and rename statements.
        """
        return IndexObject(dialect, name, schema_name=cls.qualified_for(dialect, schema))

    @classmethod
    def declared(cls, model: Any, schema: str | None) -> str | None:
        """The schema one record twin declares, as its own backend can spell it."""
        if schema is None or not schema.strip():
            return None
        dialect = cls.dialect_of(model)
        if dialect is None:
            return schema
        return cls.qualified_for(dialect, schema)

    @classmethod
    def dialect_of(cls, model: Any) -> Any:
        """The dialect of the backend *model* is bound to, or ``None``.

        No backend configured (a declaration read on its own, as a test does)
        and no dialect on it both answer ``None``; the caller keeps the
        declaration as stated.
        """
        try:
            backend = model.backend()
        except DatabaseError:
            return None
        return getattr(backend, "dialect", None)


class TaskQueueSchemaScope:
    """The per-operation schema target the record twins read.

    A context variable, not a module singleton: each connection scope or
    migration run binds its own target and resets it on exit, so two storage
    modules with different schemas never see each other's placement.
    """

    _current: ClassVar[ContextVar[str | None]] = ContextVar(
        "agentplane_task_queue_schema", default=None
    )

    @classmethod
    def current(cls) -> str | None:
        """The schema target bound to the current context, if any."""
        return cls._current.get()

    @classmethod
    def bind(cls, schema: str | None) -> Token[str | None]:
        """Bind *schema* for the current context; returns the reset token."""
        return cls._current.set(schema)

    @classmethod
    def reset(cls, token: Token[str | None]) -> None:
        """Restore the previous target."""
        cls._current.reset(token)

    @classmethod
    @contextmanager
    def using(cls, schema: str | None) -> Iterator[None]:
        """Bind *schema* for the block when one is given; otherwise inherit.

        An explicit ``None`` does not clear an outer scope, because a module
        bound to a schema hands that schema down to the history and managers
        that run inside its connection scope.
        """
        if schema is None:
            yield
            return
        token = cls.bind(schema)
        try:
            yield
        finally:
            cls.reset(token)


__all__ = [
    "TaskQueueSchemaPlacement",
    "TaskQueueSchemaScope",
]
