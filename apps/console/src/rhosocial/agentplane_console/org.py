# apps/console/src/rhosocial/agentplane_console/org.py

"""The organisation the console pages show: accounts, identities and roles.

The console reads the identity library directly and stays out of its way:

- no Keycloak call and no HTTP hop — the shared identity database is authoritative;
- the library's models are bound to one backend for the duration of one call and
  then put back exactly as they were, because model binding is class-level state
  that the rest of the process also uses;
- one lock per directory serialises those calls, so two console pages cannot
  interleave their bindings.

Audit rows follow the same rule, with one addition: a failing audit write never
fails the change it describes — it is appended to a fallback file instead.

Only the async models are used; the console is an async application.
"""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import AsyncIterator, Iterable
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from rhosocial.user.integration.directory import (
    DirectoryDeletion,
    DirectoryGroup,
    DirectoryMembership,
    DirectorySnapshot,
    DirectoryUser,
    PermissionCatalogEntry,
)
from rhosocial.user.models.audit.models import AsyncAuditLog
from rhosocial.user.models.identity.federation import AsyncExternalIdentity
from rhosocial.user.models.identity.models import AsyncUser
from rhosocial.user.models.integration.tombstones import AsyncDirectoryDeletionRow
from rhosocial.user.models.rbac.groups import AsyncGroup, AsyncGroupRole, AsyncUserGroup
from rhosocial.user.models.rbac.models import (
    AsyncPermission,
    AsyncRole,
    AsyncRolePermission,
    AsyncUserRole,
)

from rhosocial.agentplane.core.connection.async_ import borrow

if TYPE_CHECKING:
    from rhosocial.activerecord.backend.base import AsyncStorageBackend
    from rhosocial.activerecord.connection.pool.async_pool import AsyncBackendPool


class DirectoryBackends(Protocol):
    """Where one directory call gets the backend its models resolve to."""

    def binding(self) -> AbstractAsyncContextManager[None]: ...


class FixedDirectoryBackends:
    """A backend the caller owns: the models are bound to it for one call.

    Model binding is class-level state that the rest of the process also uses,
    so the previous configuration is restored whatever the call does and one
    call at a time holds the lock.
    """

    def __init__(self, backend: AsyncStorageBackend, models: Iterable[type[Any]]) -> None:
        self._backend = backend
        self._models = tuple(models)
        self._lock = asyncio.Lock()

    @asynccontextmanager
    async def binding(self) -> AsyncIterator[None]:
        async with self._lock:
            previous = [(model, model.__backend__) for model in self._models]
            for model, _configured in previous:
                model.__backend__ = self._backend
            try:
                yield
            finally:
                for model, configured in previous:
                    model.__backend__ = configured


class PooledDirectoryBackends:
    """The pool the container owns: one borrowed backend per call.

    Borrowing sets the library's connection context, so ``model.backend()``
    resolves to the borrowed backend for the whole call without touching
    class-level state. Two calls can therefore run at the same time, and each
    sees its own connection; the pool maps an acquire timeout to
    ``service_unavailable``.
    """

    def __init__(self, pool: AsyncBackendPool) -> None:
        self._pool = pool

    @asynccontextmanager
    async def binding(self) -> AsyncIterator[None]:
        async with borrow(self._pool):
            yield


@dataclass(frozen=True)
class IdentityView:
    """One external account linked to a local user."""

    provider: str
    subject: str
    display_name: str


@dataclass(frozen=True)
class UserRow:
    """One account as a page needs it: who it is and what it may do."""

    id: int
    identities: tuple[IdentityView, ...]
    roles: tuple[str, ...]


@dataclass(frozen=True)
class GroupRow:
    """One group with the size of its membership and of its role set."""

    id: int
    name: str
    parent: str
    members: int
    roles: int


@dataclass(frozen=True)
class MemberRow:
    """One account inside a group, labelled by its external identity."""

    user_id: int
    label: str


@dataclass(frozen=True)
class PermissionRow:
    """One permission and how many roles grant it."""

    id: int
    name: str
    resource: str
    action: str
    effect: str
    roles: int


@dataclass(frozen=True)
class AuditRow:
    """One audit row, with the instant already rendered as ISO 8601 UTC."""

    id: int
    action: str
    entity_type: str
    entity_id: str
    actor_user_id: int | None
    at: str


@dataclass(frozen=True)
class RoleRow:
    """One role with the size of its grant and of its membership."""

    id: int
    name: str
    description: str
    permissions: int
    members: int


class UserDirectory:
    """Read and write the organisation stored in the identity library.

    Two sources are possible: a backend the caller owns (a test, a one-shot
    command) or the pool the assembly root owns (the served application). In
    both cases the library's models are resolved per call rather than at import
    time.
    """

    #: Every model a page may touch, so a call binds the whole set at once.
    MODELS = (
        AsyncUser,
        AsyncExternalIdentity,
        AsyncRole,
        AsyncPermission,
        AsyncRolePermission,
        AsyncUserRole,
        AsyncGroup,
        AsyncUserGroup,
        AsyncGroupRole,
        AsyncAuditLog,
        AsyncDirectoryDeletionRow,
    )

    #: The epoch every stored instant is measured against, for ``version``.
    EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)

    #: Where a call gets the backend its models should resolve to.
    _backends: DirectoryBackends

    def __init__(
        self,
        backend: AsyncStorageBackend | None = None,
        *,
        pool: AsyncBackendPool | None = None,
    ) -> None:
        if pool is not None:
            if backend is not None:
                raise TypeError("UserDirectory takes a backend or a pool, not both")
            self._backends = PooledDirectoryBackends(pool)
            return
        if backend is None:
            raise TypeError("UserDirectory needs a backend= or a pool=")
        self._backends = FixedDirectoryBackends(backend, self.MODELS)

    # --- reading -----------------------------------------------------------

    async def users(self) -> tuple[UserRow, ...]:
        """Every account, with its identities and its role names."""
        async with self._binding():
            accounts = sorted(await AsyncUser.query().all(), key=lambda row: row.id)
            identities = sorted(
                await AsyncExternalIdentity.query().all(),
                key=lambda row: (row.user_id, row.provider, row.subject),
            )
            links = await AsyncUserRole.query().all()
            names = {role.id: role.name for role in await AsyncRole.query().all()}

            views: dict[int, list[IdentityView]] = {}
            for identity in identities:
                views.setdefault(identity.user_id, []).append(
                    IdentityView(
                        provider=identity.provider,
                        subject=identity.subject,
                        display_name=identity.display_name or "",
                    )
                )

            granted: dict[int, list[str]] = {}
            for link in links:
                name = names.get(link.role_id)
                if name is not None:
                    granted.setdefault(link.user_id, []).append(name)

            return tuple(
                UserRow(
                    id=account.id,
                    identities=tuple(views.get(account.id, ())),
                    roles=tuple(sorted(granted.get(account.id, ()))),
                )
                for account in accounts
            )

    async def roles(self) -> tuple[RoleRow, ...]:
        """Every role, with its permission count and its member count."""
        async with self._binding():
            roles = sorted(await AsyncRole.query().all(), key=lambda row: row.name)
            grants = await AsyncRolePermission.query().all()
            links = await AsyncUserRole.query().all()

            permissions = self._tally(grant.role_id for grant in grants)
            members = self._tally(link.role_id for link in links)

            return tuple(
                RoleRow(
                    id=role.id,
                    name=role.name,
                    description=role.description or "",
                    permissions=permissions.get(role.id, 0),
                    members=members.get(role.id, 0),
                )
                for role in roles
            )

    async def groups(self) -> tuple[GroupRow, ...]:
        """Every group, with its parent's name and its two sizes."""
        async with self._binding():
            groups = sorted(await AsyncGroup.query().all(), key=lambda row: row.name)
            names = {group.id: group.name for group in groups}
            members = self._tally(link.group_id for link in await AsyncUserGroup.query().all())
            roles = self._tally(link.group_id for link in await AsyncGroupRole.query().all())
            return tuple(
                GroupRow(
                    id=group.id,
                    name=group.name,
                    parent=names.get(group.parent_id, "") if group.parent_id else "",
                    members=members.get(group.id, 0),
                    roles=roles.get(group.id, 0),
                )
                for group in groups
            )

    async def group_members(self, group_id: int) -> tuple[MemberRow, ...]:
        """The accounts in one group, named by their external identity."""
        async with self._binding():
            links = await AsyncUserGroup.query().where(AsyncUserGroup.c.group_id == group_id).all()
            wanted = {link.user_id for link in links}
            if not wanted:
                return ()
            labels: dict[int, str] = {}
            for identity in await AsyncExternalIdentity.query().all():
                if identity.user_id in wanted and identity.user_id not in labels:
                    labels[identity.user_id] = identity.display_name or identity.subject
            return tuple(
                MemberRow(user_id=user_id, label=labels.get(user_id, f"#{user_id}"))
                for user_id in sorted(wanted)
            )

    async def permissions(self) -> tuple[PermissionRow, ...]:
        """Every permission, with how many roles grant it."""
        async with self._binding():
            rows = sorted(await AsyncPermission.query().all(), key=lambda row: row.name)
            grants = self._tally(
                grant.permission_id for grant in await AsyncRolePermission.query().all()
            )
            return tuple(
                PermissionRow(
                    id=row.id,
                    name=row.name,
                    resource=row.resource,
                    action=row.action,
                    effect=row.effect,
                    roles=grants.get(row.id, 0),
                )
                for row in rows
            )

    async def snapshot(self, since: int = 0) -> DirectorySnapshot:
        """The directory as one protocol-independent snapshot.

        Users, groups, memberships and permissions are always sent whole: an
        entity row carries its own ``updated_at``, so a client can tell what is
        new by comparing timestamps. Only removals need help -- the row is gone
        -- which is what ``directory_deletions`` records; *since* (epoch
        microseconds, ``0`` for "from the beginning") narrows exactly that list.

        ``version`` is the newest instant any relevant row carries: entity
        updates through ``updated_at``, removals through the tombstones. It is
        rounded to the integer the contract uses, so passing it back as *since*
        asks for every tombstone the client has not applied.

        ``full`` says whether this answer was asked for from the beginning.
        """
        async with self._binding():
            accounts = sorted(await AsyncUser.query().all(), key=lambda row: row.id)
            identities = sorted(
                await AsyncExternalIdentity.query().all(),
                key=lambda row: (row.user_id, row.provider, row.subject),
            )
            role_rows = await AsyncRole.query().all()
            role_names = {role.id: role.name for role in role_rows}
            user_links = await AsyncUserRole.query().all()
            groups = sorted(await AsyncGroup.query().all(), key=lambda row: row.id)
            group_links = await AsyncGroupRole.query().all()
            memberships = sorted(
                await AsyncUserGroup.query().all(),
                key=lambda row: (row.group_id, row.user_id),
            )
            permissions = sorted(await AsyncPermission.query().all(), key=lambda row: row.name)
            permission_links = await AsyncRolePermission.query().all()
            tombstones = sorted(
                await AsyncDirectoryDeletionRow.query().all(), key=lambda row: row.id
            )

            granted: dict[int, list[str]] = {}
            for link in user_links:
                name = role_names.get(link.role_id)
                if name is not None:
                    granted.setdefault(link.user_id, []).append(name)

            by_user: dict[int, list[AsyncExternalIdentity]] = {}
            for identity in identities:
                by_user.setdefault(identity.user_id, []).append(identity)

            users: list[DirectoryUser] = []
            for account in accounts:
                names = tuple(sorted(granted.get(account.id, ())))
                # A user with no external identity is still listed, once, with
                # empty provider and subject: its existence is a fact.
                linked = by_user.get(account.id) or (None,)
                for identity in linked:
                    users.append(
                        DirectoryUser(
                            user_id=account.id,
                            subject="" if identity is None else identity.subject,
                            provider="" if identity is None else identity.provider,
                            display_name=("" if identity is None else identity.display_name or ""),
                            status=self._status(account),
                            roles=names,
                        )
                    )

            group_roles: dict[int, list[str]] = {}
            for link in group_links:
                name = role_names.get(link.role_id)
                if name is not None:
                    group_roles.setdefault(link.group_id, []).append(name)

            instants = (
                [self._epoch_micros(row.updated_at) for row in accounts]
                + [self._epoch_micros(row.updated_at) for row in role_rows]
                + [self._epoch_micros(row.updated_at) for row in groups]
                + [self._epoch_micros(row.updated_at) for row in memberships]
                + [self._epoch_micros(row.updated_at) for row in user_links]
                + [self._epoch_micros(row.updated_at) for row in group_links]
                + [self._epoch_micros(row.updated_at) for row in permission_links]
                + [self._epoch_micros(row.occurred_at) for row in tombstones]
            )

            return DirectorySnapshot(
                version=max(instants) if instants else 0,
                full=since == 0,
                users=tuple(users),
                groups=tuple(
                    DirectoryGroup(
                        group_id=group.id,
                        name=group.name,
                        parent_id=group.parent_id,
                        roles=tuple(sorted(group_roles.get(group.id, ()))),
                    )
                    for group in groups
                ),
                memberships=tuple(
                    DirectoryMembership(group_id=row.group_id, user_id=row.user_id)
                    for row in memberships
                ),
                permissions=tuple(
                    PermissionCatalogEntry(
                        name=row.name,
                        resource=row.resource,
                        action=row.action,
                        effect=row.effect,
                    )
                    for row in permissions
                ),
                deletions=tuple(
                    DirectoryDeletion(
                        entity_type=row.entity_type,
                        entity_id=row.entity_id,
                        occurred_at=self._instant(row.occurred_at),
                    )
                    for row in tombstones
                    if since == 0 or self._epoch_micros(row.occurred_at) > since
                ),
            )

    async def audit_rows(
        self,
        *,
        limit: int = 100,
        action: str = "",
        entity_type: str = "",
    ) -> tuple[AuditRow, ...]:
        """The newest audit rows, optionally filtered, newest first."""
        async with self._binding():
            query = AsyncAuditLog.query()
            if action:
                query = query.where(AsyncAuditLog.c.action == action)
            if entity_type:
                query = query.where(AsyncAuditLog.c.entity_type == entity_type)
            rows = await (
                query.order_by((AsyncAuditLog.c.id, "DESC")).limit(max(1, min(limit, 500))).all()
            )
            return tuple(
                AuditRow(
                    id=row.id,
                    action=row.action,
                    entity_type=row.entity_type,
                    entity_id=row.entity_id,
                    actor_user_id=row.actor_user_id,
                    at=self._instant(row.occurred_at),
                )
                for row in rows
            )

    async def table_counts(self) -> dict[str, int]:
        """Every table the console reads, counted once (the CLI reports it)."""
        async with self._binding():
            return {
                "users": await AsyncUser.query().count(),
                "roles": await AsyncRole.query().count(),
                "permissions": await AsyncPermission.query().count(),
                "groups": await AsyncGroup.query().count(),
                "user_roles": await AsyncUserRole.query().count(),
                "audit": await AsyncAuditLog.query().count(),
            }

    async def counts(self) -> dict[str, int]:
        """The three numbers the dashboard shows."""
        async with self._binding():
            return {
                "users": await AsyncUser.query().count(),
                "roles": await AsyncRole.query().count(),
                "permissions": await AsyncPermission.query().count(),
            }

    # --- writing -----------------------------------------------------------

    async def assign(self, user_id: int, role_name: str) -> bool:
        """Grant *role_name* to *user_id*; ``False`` when nothing changed."""
        async with self._binding():
            role = await self._role(role_name)
            if role is None or not await self._account_exists(user_id):
                return False
            held = (
                AsyncUserRole.query()
                .where(AsyncUserRole.c.user_id == user_id)
                .where(AsyncUserRole.c.role_id == role.id)
            )
            if await held.exists():
                return False
            await AsyncUserRole(user_id=user_id, role_id=role.id).save()
            return True

    async def revoke(self, user_id: int, role_name: str) -> bool:
        """Take *role_name* away from *user_id*; ``False`` when nothing changed."""
        async with self._binding():
            role = await self._role(role_name)
            if role is None or not await self._account_exists(user_id):
                return False
            removed = await (
                AsyncUserRole.query()
                .where(AsyncUserRole.c.user_id == user_id)
                .where(AsyncUserRole.c.role_id == role.id)
                .delete_all()
            )
            return removed > 0

    async def add_member(self, group_id: int, user_id: int) -> bool:
        """Put *user_id* in *group_id*; ``False`` when nothing changed."""
        async with self._binding():
            if await AsyncGroup.find_one(group_id) is None:
                return False
            if await AsyncUser.find_one(user_id) is None:
                return False
            held = (
                AsyncUserGroup.query()
                .where(AsyncUserGroup.c.group_id == group_id)
                .where(AsyncUserGroup.c.user_id == user_id)
            )
            if await held.exists():
                return False
            await AsyncUserGroup(group_id=group_id, user_id=user_id).save()
            return True

    async def remove_member(self, group_id: int, user_id: int) -> bool:
        """Take *user_id* out of *group_id*; ``False`` when nothing changed."""
        async with self._binding():
            removed = await (
                AsyncUserGroup.query()
                .where(AsyncUserGroup.c.group_id == group_id)
                .where(AsyncUserGroup.c.user_id == user_id)
                .delete_all()
            )
            return removed > 0

    async def audit(
        self,
        *,
        actor_subject: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        before: object = None,
        after: object = None,
        fallback_path: str | None = None,
    ) -> None:
        """Record one change, and never fail the change it describes.

        *actor_subject* is the external subject of the account that acted; it is
        resolved to a local account id, and left unset when no link exists.
        When the audit row cannot be written, it goes to *fallback_path* as one
        JSON line (when a path is given) and the call still returns quietly.
        """
        try:
            async with self._binding():
                await AsyncAuditLog.record(
                    entity_type=entity_type,
                    entity_id=entity_id,
                    action=action,
                    before=before,
                    after=after,
                    actor_user_id=await self._actor(actor_subject),
                )
        except Exception:
            if fallback_path is not None:
                self._fallback(
                    fallback_path,
                    actor_subject=actor_subject,
                    action=action,
                    entity_type=entity_type,
                    entity_id=entity_id,
                    before=before,
                    after=after,
                )

    # --- internals ---------------------------------------------------------

    @asynccontextmanager
    async def _binding(self) -> AsyncIterator[None]:
        """Resolve the backend this directory's models use for one call.

        The source decides how: a fixed backend is bound and restored under its
        lock, a pooled backend borrows one connection for the call's length. The
        previous binding is restored whatever the call does, so a caller that
        configured the models itself (a test, another service) keeps its own
        configuration.
        """
        async with self._backends.binding():
            yield

    async def _role(self, name: str) -> AsyncRole | None:
        """The role called *name*, or ``None`` when no such role exists."""
        return await AsyncRole.query().where(AsyncRole.c.name == name).one()

    async def _account_exists(self, user_id: int) -> bool:
        """Whether *user_id* names an account."""
        return await AsyncUser.find_one(user_id) is not None

    async def _actor(self, subject: str | None) -> int | None:
        """The local account an external *subject* is linked to, or ``None``."""
        if subject is None:
            return None
        identity = (
            await AsyncExternalIdentity.query()
            .where(AsyncExternalIdentity.c.subject == subject)
            .one()
        )
        return None if identity is None else identity.user_id

    @staticmethod
    def _fallback(
        path: str,
        *,
        actor_subject: str | None,
        action: str,
        entity_type: str,
        entity_id: str,
        before: object,
        after: object,
    ) -> None:
        """Append one JSON line to *path*; a failing disk changes nothing."""
        payload = {
            "actor_subject": actor_subject,
            "action": action,
            "entity_type": entity_type,
            "entity_id": entity_id,
            "before": before,
            "after": after,
            "occurred_at": datetime.now(timezone.utc).isoformat(),
        }
        try:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(payload, default=str, ensure_ascii=False) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
        except Exception:
            # The fallback is the last resort; it cannot fail the caller too.
            return

    @staticmethod
    def _instant(value: object) -> str:
        """One stored instant as ISO 8601 in UTC, whatever the column held."""
        if isinstance(value, datetime):
            instant = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return instant.astimezone(timezone.utc).isoformat()
        return str(value)

    @staticmethod
    def _status(account: object) -> str:
        """The account's stored status, or ``active`` when it carries none.

        The identity row is deliberately minimal (an id and timestamps), so a
        deployment without a status column still gets an answer that says what
        the account is: active. A derived model with a status column wins.
        """
        return str(getattr(account, "status", "") or "active")

    @classmethod
    def _epoch_micros(cls, value: object) -> int:
        """One stored instant as epoch microseconds (``0`` when unusable).

        Integer arithmetic keeps the last microsecond intact; the value is
        compared against, and handed back as, the contract's ``since``.
        """
        instant = value
        if isinstance(instant, str):
            try:
                instant = datetime.fromisoformat(instant)
            except ValueError:
                return 0
        if not isinstance(instant, datetime):
            return 0
        if instant.tzinfo is None:
            instant = instant.replace(tzinfo=timezone.utc)
        delta = instant.astimezone(timezone.utc) - cls.EPOCH
        return (delta.days * 86_400 + delta.seconds) * 1_000_000 + delta.microseconds

    @staticmethod
    def _tally(keys: Iterable[int]) -> dict[int, int]:
        """Count how often each key appears."""
        counts: dict[int, int] = {}
        for key in keys:
            counts[key] = counts.get(key, 0) + 1
        return counts
