# apps/console/src/rhosocial/agentplane_console/config.py

"""The system configuration: one table, one codec, one typed store.

A deployment's settings have outgrown environment variables: they are typed,
they change without a rebuild, and every change should leave a trace. This
module moves them into ``system_settings`` rows while keeping the environment
for bootstrap only (the database, the bind address, the certificate paths and
the master key that unlocks stored secrets).

Three pieces:

- ``SystemSetting`` / ``AsyncSystemSetting`` -- the row: a namespace, a key, a
  JSON value or an encrypted secret, and who last changed it.
- ``SecretCodec`` -- Fernet over a master key (several keys allow rotation).
- ``ConfigStore`` -- the typed view: validate a value against
  ``ConsoleSettings``' own annotations, read it back decoded, and audit writes.

The store binds the library's models to its backend per call, exactly as the
organisation service does, because model binding is class-level state.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterable, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Annotated, Any, ClassVar

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from pydantic import TypeAdapter
from pydantic import ValidationError as PydanticValidationError
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from rhosocial.activerecord.backend.expression import ColumnUniqueConstraint
from rhosocial.activerecord.backend.expression.types import (
    IntegerType,
    TextType,
    VarCharType,
)
from rhosocial.activerecord.base import UseConstraint, UseSqlType
from rhosocial.activerecord.base.field_proxy import FieldProxy
from rhosocial.activerecord.field import DefaultTimestampMixin, IntegerPKMixin
from rhosocial.activerecord.model import ActiveRecord, AsyncActiveRecord
from rhosocial.user.audit.models import AsyncAuditLog

from .settings import ConsoleSettings


class SecretUnavailableError(RuntimeError):
    """A stored secret cannot be read: no key, or the key is not the right one."""


class SystemSetting(IntegerPKMixin, DefaultTimestampMixin, ActiveRecord):
    """One configuration row: a JSON value or an encrypted secret."""

    @classmethod
    def table_name(cls):
        return "system_settings"

    namespace: Annotated[
        str,
        UseSqlType(VarCharType(length=64)),
        # One key per namespace; the anchor must be the leftmost column.
        UseConstraint(ColumnUniqueConstraint, columns=["namespace", "key"]),
    ]
    key: Annotated[str, UseSqlType(VarCharType(length=128))]
    value: Annotated[str | None, UseSqlType(TextType())] = None
    secret: Annotated[str | None, UseSqlType(TextType())] = None
    updated_by: Annotated[int | None, UseSqlType(IntegerType())] = None

    c: ClassVar[FieldProxy] = FieldProxy()


class AsyncSystemSetting(IntegerPKMixin, DefaultTimestampMixin, AsyncActiveRecord):
    """Asynchronous twin of :class:`SystemSetting`."""

    @classmethod
    def table_name(cls):
        return "system_settings"

    namespace: Annotated[
        str,
        UseSqlType(VarCharType(length=64)),
        # One key per namespace; the anchor must be the leftmost column.
        UseConstraint(ColumnUniqueConstraint, columns=["namespace", "key"]),
    ]
    key: Annotated[str, UseSqlType(VarCharType(length=128))]
    value: Annotated[str | None, UseSqlType(TextType())] = None
    secret: Annotated[str | None, UseSqlType(TextType())] = None
    updated_by: Annotated[int | None, UseSqlType(IntegerType())] = None

    c: ClassVar[FieldProxy] = FieldProxy()


@dataclass(frozen=True)
class ConfigEntry:
    """One stored setting as a reader sees it: decoded, and marked if secret."""

    key: str
    value: Any
    secret: bool = False
    updated_at: str = ""
    updated_by: int | None = None

    @property
    def display(self) -> str:
        """The value as a line prints it: a secret is never printed."""
        return "***" if self.secret else str(self.value)


class SecretCodec:
    """Encrypt and decrypt stored secrets with the deployment's master keys.

    ``CONSOLE_MASTER_KEY`` holds one or more comma-separated Fernet keys. The
    first key encrypts; every key can decrypt, so rotation is: prepend a new
    key, re-encrypt, then drop the old one.
    """

    ENV = "CONSOLE_MASTER_KEY"

    def __init__(self, keys: Iterable[str]) -> None:
        material = [key.strip().encode("ascii") for key in keys if key.strip()]
        if not material:
            raise ValueError("a secret codec needs at least one master key")
        self._fernet = MultiFernet([Fernet(key) for key in material])

    @classmethod
    def from_environment(cls, raw: str | None = None) -> SecretCodec | None:
        """The codec the deployment configured, or ``None`` when it configured none."""
        value = raw if raw is not None else os.environ.get(cls.ENV, "")
        keys = [part for part in value.split(",") if part.strip()]
        return cls(keys) if keys else None

    def encrypt(self, text: str) -> str:
        """One secret as an ASCII token safe for a text column."""
        return self._fernet.encrypt(text.encode("utf-8")).decode("ascii")

    def decrypt(self, token: str) -> str:
        """The plaintext behind *token*, or :class:`SecretUnavailableError`."""
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise SecretUnavailableError(
                "the stored secret cannot be decrypted with the configured master key"
            ) from exc

    def rotate(self, token: str) -> str:
        """Re-encrypt *token* with the first key (rotation)."""
        try:
            return self._fernet.rotate(token.encode("ascii")).decode("ascii")
        except (InvalidToken, ValueError) as exc:
            raise SecretUnavailableError(
                "the stored secret cannot be rotated with the configured master key"
            ) from exc


class ConfigStore:
    """The typed view over ``system_settings`` for one namespace.

    The backend is the identity database's; the models are bound per call under
    one lock, because binding is class-level state the rest of the process also
    uses. Every write is validated against ``ConsoleSettings``' annotations
    first, so a bad value never reaches the table, and is audited after.
    """

    #: The namespace the console's own settings use.
    NAMESPACE = "console"

    #: Settings that can only come from the bootstrap environment: storing the
    #: key that decrypts the table inside the table is circular.
    RESERVED = frozenset({"master_key"})

    #: Every model a call may touch, so a call binds the whole set at once.
    MODELS = (AsyncSystemSetting, AsyncAuditLog)

    def __init__(
        self,
        backend: Any,
        *,
        namespace: str = NAMESPACE,
        codec: SecretCodec | None = None,
    ) -> None:
        self._backend = backend
        self._namespace = namespace
        self._codec = codec
        self._loaded: dict[str, Any] = {}
        self._lock = asyncio.Lock()

    # --- schema ------------------------------------------------------------

    async def migrate(self) -> None:
        """Create this store's table when the deployment has not yet.

        The identity schema belongs to the identity application; this one table
        belongs to the console, so the console owns its creation. The statement
        is derived from the model itself (the backend's table DDL), not written
        by hand, so a field added to the model is a column here too.
        """
        from rhosocial.activerecord.backend.options import ExecutionOptions
        from rhosocial.activerecord.backend.schema import StatementType
        from rhosocial.activerecord.base.derivation import _TableDeriver

        async with self._binding():
            deriver = _TableDeriver(AsyncSystemSetting, self._backend.dialect)
            statements = deriver.create_statements(
                prefer_inline=self._backend.dialect.supports_inline_index(),
                if_not_exists=self._backend.dialect.supports_if_exists_table(),
            )
            for statement in statements:
                sql, params = statement.to_sql()
                await self._backend.execute(
                    sql, params, options=ExecutionOptions(stmt_type=StatementType.DDL)
                )

    # --- reading -----------------------------------------------------------

    async def entries(self) -> tuple[ConfigEntry, ...]:
        """Every row of this namespace, decoded, in key order."""
        async with self._binding():
            rows = await (
                AsyncSystemSetting.query()
                .where(AsyncSystemSetting.c.namespace == self._namespace)
                .all()
            )
            return tuple(self._entry(row) for row in sorted(rows, key=lambda row: row.key))

    async def load(self) -> dict[str, Any]:
        """Read the table once and cache it; returns what was cached."""
        self._loaded = {entry.key: entry.value for entry in await self.entries()}
        return dict(self._loaded)

    def values(self) -> Mapping[str, Any]:
        """The values loaded last (empty before the first :meth:`load`).

        This is the synchronous half of ``SettingsProvider``: loading is async,
        reading is not, so a pydantic-settings source can consume it.
        """
        return dict(self._loaded)

    async def view(self, keys: Iterable[str] | None = None) -> tuple[ConfigEntry, ...]:
        """The entries named by *keys* (all when ``None`` or empty)."""
        entries = await self.entries()
        if keys is None:
            return entries
        wanted = set(keys)
        if not wanted:
            return entries
        return tuple(entry for entry in entries if entry.key in wanted)

    async def overridden(self, settings: ConsoleSettings) -> ConsoleSettings:
        """*settings* with every stored value applied on top."""
        values = await self.load()
        known = {name: value for name, value in values.items() if name in self.known()}
        return replace(settings, **known)

    # --- writing -----------------------------------------------------------

    async def update(
        self,
        values: Mapping[str, Any],
        *,
        secrets: Mapping[str, str] | None = None,
        actor_user_id: int | None = None,
    ) -> int:
        """Store every pair, validated first; returns the number of changed rows.

        A plain value is JSON-encoded; a secret is encrypted and refuses to be
        stored when the deployment configured no master key.
        """
        hidden = {key: str(value) for key, value in (secrets or {}).items()}
        reserved = sorted((set(values) | set(hidden)) & self.RESERVED)
        if reserved:
            raise ValueError("not storable in the settings table: " + ", ".join(reserved))
        plain = self.validate(values)
        if hidden:
            self.validate(hidden)
        if hidden and self._codec is None:
            raise SecretUnavailableError("storing a secret needs CONSOLE_MASTER_KEY (a Fernet key)")
        async with self._binding():
            changed = 0
            for key, value in plain.items():
                changed += await self._store(key, value=value, actor_user_id=actor_user_id)
            for key, value in hidden.items():
                changed += await self._store(
                    key,
                    secret=self._codec.encrypt(str(value)) if self._codec else None,
                    actor_user_id=actor_user_id,
                )
            return changed

    async def remove(self, keys: Iterable[str], *, actor_user_id: int | None = None) -> int:
        """Delete every named key; returns how many rows went away."""
        wanted = [key for key in dict.fromkeys(keys) if key]
        if not wanted:
            return 0
        async with self._binding():
            removed = 0
            for key in wanted:
                row = await self._row(key)
                if row is None:
                    continue
                # Removing needs no plaintext: a secret is recorded as masked,
                # so an unset works even when the master key is not at hand.
                if row.secret is not None:
                    before: Any = "***"
                else:
                    before = self._entry(row).value
                await row.delete()
                await self._audit("setting.unset", key, before=before)
                removed += 1
            return removed

    # --- validation --------------------------------------------------------

    @staticmethod
    def known() -> dict[str, Any]:
        """``ConsoleSettings``' field annotations by name: the accepted keys."""
        import typing

        return typing.get_type_hints(ConsoleSettings)

    @classmethod
    def validate(cls, values: Mapping[str, Any]) -> dict[str, Any]:
        """Coerce every pair to its declared type, or refuse the whole batch."""
        hints = cls.known()
        unknown = sorted(set(values) - set(hints))
        if unknown:
            raise ValueError(
                "unknown settings: " + ", ".join(unknown) + " (see `config list --known`)"
            )
        checked: dict[str, Any] = {}
        for key, value in values.items():
            try:
                checked[key] = TypeAdapter(hints[key]).validate_python(value)
            except PydanticValidationError as exc:
                raise ValueError(f"{key}: {exc.errors()[0]['msg']}") from exc
        return checked

    # --- internals ---------------------------------------------------------

    @asynccontextmanager
    async def _binding(self) -> AsyncIterator[None]:
        async with self._lock:
            previous = [(model, model.__backend__) for model in self.MODELS]
            for model, _configured in previous:
                model.__backend__ = self._backend
            try:
                yield
            finally:
                for model, configured in previous:
                    model.__backend__ = configured

    def _entry(self, row: AsyncSystemSetting) -> ConfigEntry:
        if row.secret is not None:
            if self._codec is None:
                raise SecretUnavailableError(
                    f"{row.key} is a stored secret; set CONSOLE_MASTER_KEY to read it"
                )
            value: Any = self._codec.decrypt(row.secret)
            if row.key in self.known():
                value = self.validate({row.key: value})[row.key]
            secret = True
        else:
            raw = json.loads(row.value) if row.value is not None else None
            # Re-validate on the way out: JSON has no tuples, and a reader
            # should see the same types a writer validated.
            known = row.key in self.known()
            value = self.validate({row.key: raw})[row.key] if known else raw
            secret = False
        return ConfigEntry(
            key=row.key,
            value=value,
            secret=secret,
            updated_at=self._instant(row.updated_at),
            updated_by=row.updated_by,
        )

    async def _row(self, key: str) -> AsyncSystemSetting | None:
        return await (
            AsyncSystemSetting.query()
            .where(AsyncSystemSetting.c.namespace == self._namespace)
            .where(AsyncSystemSetting.c.key == key)
            .one()
        )

    async def _store(
        self,
        key: str,
        *,
        value: Any = None,
        secret: str | None = None,
        actor_user_id: int | None = None,
    ) -> int:
        """Upsert one row and audit it; ``1`` when the row changed."""
        row = await self._row(key)
        if row is None:
            row = AsyncSystemSetting(namespace=self._namespace, key=key)
        before = None if row.id is None else self._entry(row).value
        row.value = None if secret is not None else json.dumps(value, ensure_ascii=False)
        row.secret = secret
        row.updated_by = actor_user_id
        await row.save()
        await self._audit(
            "setting.set",
            key,
            before=before,
            after="***" if secret is not None else value,
            actor_user_id=actor_user_id,
        )
        return 1

    async def _audit(
        self,
        action: str,
        key: str,
        *,
        before: Any = None,
        after: Any = None,
        actor_user_id: int | None = None,
    ) -> None:
        try:
            await AsyncAuditLog.record(
                entity_type="setting",
                entity_id=f"{self._namespace}.{key}",
                action=action,
                before=before,
                after=after,
                actor_user_id=actor_user_id,
            )
        except Exception:  # noqa: BLE001 - an audit failure never fails the change
            return

    @staticmethod
    def _instant(value: object) -> str:
        """One stored instant as ISO 8601 in UTC."""
        if isinstance(value, datetime):
            instant = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return instant.astimezone(timezone.utc).isoformat()
        return str(value)


class ProviderSettingsSource(PydanticBaseSettingsSource):
    """Any :class:`SettingsProvider` as one pydantic-settings source.

    A deployment makes it the settings class's only dynamic source::

        @classmethod
        def settings_customise_sources(cls, settings_cls, init, env, dotenv, secrets):
            return (init, ProviderSettingsSource(settings_cls, store), secrets)

    The environment sources are deliberately absent from that tuple: on a
    deployment the environment is bootstrap, and the table is the settings.
    """

    def __init__(self, settings_cls: type[BaseSettings], provider: Any) -> None:
        super().__init__(settings_cls)
        self._provider = provider

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        value = self._provider.values().get(field_name)
        return value, field_name, False

    def __call__(self) -> dict[str, Any]:
        return dict(self._provider.values())


__all__ = [
    "ConfigEntry",
    "ConfigStore",
    "SecretCodec",
    "SecretUnavailableError",
    "ProviderSettingsSource",
    "SystemSetting",
    "AsyncSystemSetting",
]
