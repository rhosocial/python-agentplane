# apps/console/src/rhosocial/agentplane_console/api.py

"""The console's machine surface: typed inputs behind typed outputs.

The REST routes are a thin adapter over these models and this object. Every
request and response is a Pydantic model, so validation happens at the boundary
and a route only decides who may call it.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .access import AccessPolicy


class IdentityModel(BaseModel):
    provider: str
    subject: str
    display_name: str = ""


class UserModel(BaseModel):
    id: int
    roles: list[str] = Field(default_factory=list)
    identities: list[IdentityModel] = Field(default_factory=list)


class RoleModel(BaseModel):
    id: int
    name: str
    description: str = ""
    permissions: int = 0
    members: int = 0


class GroupModel(BaseModel):
    id: int
    name: str
    parent: str = ""
    members: int = 0
    roles: int = 0


class PermissionModel(BaseModel):
    id: int
    name: str
    resource: str = ""
    action: str = ""
    effect: str = "allow"
    roles: int = 0


class AppModel(BaseModel):
    id: str
    name: str
    version: str
    web: str = ""
    source: str = ""
    license: str = ""
    languages: list[str] = Field(default_factory=list)
    permissions: int = 0
    widgets: int = 0
    error: str = ""


class AuditModel(BaseModel):
    id: int
    at: str
    action: str
    entity_type: str
    entity_id: str
    actor_user_id: int | None = None


class ChangedModel(BaseModel):
    changed: bool


class RoleChange(BaseModel):
    """One role assignment request; the body is never a free-form mapping."""

    action: Literal["assign", "revoke"] = "assign"


class ConsoleApi:
    """The operations the REST surface exposes, independent of HTTP."""

    def __init__(
        self,
        *,
        directory: Any,
        registry: Any,
        access: AccessPolicy,
        fallback_path: str = "",
    ) -> None:
        self.directory = directory
        self.registry = registry
        self.access = access
        self.fallback_path = fallback_path

    async def users(self) -> list[UserModel]:
        return [
            UserModel(
                id=row.id,
                roles=list(row.roles),
                identities=[
                    IdentityModel(
                        provider=identity.provider,
                        subject=identity.subject,
                        display_name=identity.display_name,
                    )
                    for identity in row.identities
                ],
            )
            for row in await self.directory.users()
        ]

    async def roles(self) -> list[RoleModel]:
        return [
            RoleModel(
                id=row.id,
                name=row.name,
                description=row.description,
                permissions=row.permissions,
                members=row.members,
            )
            for row in await self.directory.roles()
        ]

    async def groups(self) -> list[GroupModel]:
        return [
            GroupModel(
                id=row.id,
                name=row.name,
                parent=row.parent,
                members=row.members,
                roles=row.roles,
            )
            for row in await self.directory.groups()
        ]

    async def permissions(self) -> list[PermissionModel]:
        return [
            PermissionModel(
                id=row.id,
                name=row.name,
                resource=row.resource,
                action=row.action,
                effect=row.effect,
                roles=row.roles,
            )
            for row in await self.directory.permissions()
        ]

    async def apps(self) -> list[AppModel]:
        return [
            AppModel(
                id=card.app_id or card.url,
                name=card.name or card.app_id or card.url,
                version=card.version,
                web=card.web,
                source=card.source,
                license=card.license,
                languages=list(card.languages),
                permissions=card.permissions,
                widgets=len(card.widgets),
                error=card.error,
            )
            for card in await self.registry.cards()
        ]

    async def audit(
        self, *, limit: int = 100, action: str = "", entity_type: str = ""
    ) -> list[AuditModel]:
        return [
            AuditModel(
                id=row.id,
                at=row.at,
                action=row.action,
                entity_type=row.entity_type,
                entity_id=row.entity_id,
                actor_user_id=row.actor_user_id,
            )
            for row in await self.directory.audit_rows(
                limit=limit, action=action, entity_type=entity_type
            )
        ]

    async def change_role(
        self,
        *,
        actor_subject: str | None,
        user_id: int,
        role: str,
        revoke: bool,
    ) -> bool:
        changed = (
            await self.directory.revoke(user_id, role)
            if revoke
            else await self.directory.assign(user_id, role)
        )
        if changed:
            await self.directory.audit(
                actor_subject=actor_subject,
                action="role.revoke" if revoke else "role.assign",
                entity_type="user_role",
                entity_id=f"{user_id}:{role}",
                fallback_path=self.fallback_path or None,
            )
        return changed

    async def change_membership(
        self,
        *,
        actor_subject: str | None,
        group_id: int,
        user_id: int,
        remove: bool,
    ) -> bool:
        changed = (
            await self.directory.remove_member(group_id, user_id)
            if remove
            else await self.directory.add_member(group_id, user_id)
        )
        if changed:
            await self.directory.audit(
                actor_subject=actor_subject,
                action="group.member.remove" if remove else "group.member.add",
                entity_type="group_member",
                entity_id=f"{group_id}:{user_id}",
                fallback_path=self.fallback_path or None,
            )
        return changed
