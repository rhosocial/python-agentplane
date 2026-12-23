# apps/console/src/rhosocial/agentplane_console/preview.py

"""Render every console page from fixtures, without a database or a network.

Static observation is how a page change is reviewed: the same neutral page
object, the same templates, sample data, written to a directory. It is also the
subject of the fixture tests, so a page that only works with a live system is
caught before it ships.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from rhosocial.agentplane.assist import (
    MessagePart,
    TextPart,
    UIChoicePart,
    UIConfirmPart,
    UIDiffPart,
    UIErrorPart,
    UIField,
    UIFormPart,
    UIMediaPart,
    UIOption,
    UITablePart,
    UITextPart,
)
from rhosocial.agentplane.registry.manifest import WidgetDescriptor
from rhosocial.agentplane.security.base import Principal

from .access import ConsolePermissions
from .org import AuditRow, GroupRow, IdentityView, MemberRow, PermissionRow, RoleRow, UserRow
from .pages import ConsolePages
from .registry import AppCard
from .settings import ConsoleSettings
from .widgets import WidgetService


class PreviewDirectory:
    """The organisation fixtures every page renders from."""

    async def users(self) -> tuple[UserRow, ...]:
        return (
            UserRow(
                id=1,
                identities=(
                    IdentityView(provider="keycloak", subject="a1", display_name="Alice Chen"),
                ),
                roles=("super_admin", "auditor"),
            ),
            UserRow(
                id=2,
                identities=(
                    IdentityView(provider="keycloak", subject="b2", display_name="Bob Wang"),
                ),
                roles=("user",),
            ),
            UserRow(id=3, identities=(), roles=()),
        )

    async def roles(self) -> tuple[RoleRow, ...]:
        return (
            RoleRow(id=1, name="super_admin", description="Everything", permissions=1, members=1),
            RoleRow(id=2, name="auditor", description="Read only", permissions=4, members=1),
            RoleRow(id=3, name="user", description="Own profile", permissions=2, members=1),
        )

    async def groups(self) -> tuple[GroupRow, ...]:
        return (
            GroupRow(id=1, name="platform", parent="", members=2, roles=1),
            GroupRow(id=2, name="platform-ops", parent="platform", members=1, roles=1),
        )

    async def group_members(self, group_id: int) -> tuple[MemberRow, ...]:
        rows = {1: ((1, "Alice Chen"), (2, "Bob Wang")), 2: ((2, "Bob Wang"),)}
        members = rows.get(group_id, ())
        return tuple(MemberRow(user_id=user_id, label=label) for user_id, label in members)

    async def permissions(self) -> tuple[PermissionRow, ...]:
        return (
            PermissionRow(
                id=1,
                name="user.users:read",
                resource="user.users",
                action="read",
                effect="allow",
                roles=2,
            ),
            PermissionRow(
                id=2,
                name="user.self:write",
                resource="user.self",
                action="write",
                effect="allow",
                roles=1,
            ),
            PermissionRow(
                id=3,
                name="ghat.repos:read",
                resource="ghat.repos",
                action="read",
                effect="allow",
                roles=1,
            ),
        )

    async def audit_rows(
        self, *, limit: int = 100, action: str = "", entity_type: str = ""
    ) -> tuple[AuditRow, ...]:
        rows = (
            AuditRow(
                id=3,
                action="role.assign",
                entity_type="user_role",
                entity_id="2:auditor",
                actor_user_id=1,
                at="2026-12-17T09:30:00+00:00",
            ),
            AuditRow(
                id=2,
                action="group.member.add",
                entity_type="group_member",
                entity_id="1:2",
                actor_user_id=1,
                at="2026-12-17T09:00:00+00:00",
            ),
            AuditRow(
                id=1,
                action="account.disable",
                entity_type="account",
                entity_id="b2",
                actor_user_id=1,
                at="2026-12-16T18:45:00+00:00",
            ),
        )
        selected = [row for row in rows if not action or row.action == action]
        selected = [row for row in selected if not entity_type or row.entity_type == entity_type]
        return tuple(selected[:limit])

    async def counts(self) -> dict[str, int]:
        return {"users": 3, "roles": 3, "permissions": 3}


class PreviewIdentity:
    """Two Keycloak accounts and the realm roles the console offers."""

    async def users(self, search: str = "") -> tuple[Any, ...]:
        from .identity import RealmUser

        rows = (
            RealmUser(
                id="a1",
                username="demo.alice",
                email="alice@example.com",
                enabled=True,
                roles=("console-admin",),
            ),
            RealmUser(
                id="b2",
                username="demo.bob",
                email="bob@example.com",
                enabled=False,
                roles=(),
            ),
        )
        return tuple(row for row in rows if not search or search in row.username)

    async def roles(self) -> tuple[Any, ...]:
        from .identity import RealmRole

        return (
            RealmRole(id="r1", name="console-admin", description="Console administration"),
            RealmRole(id="r2", name="ghat-admin", description="Tracker administration"),
        )


class PreviewRegistry:
    """One reachable application and one that did not answer."""

    async def cards(self) -> tuple[AppCard, ...]:
        return (
            AppCard(
                url="https://tracker.example",
                app_id="ghat",
                name="GitHub Actions Tracker",
                version="1.0.0-dev1",
                languages=("en", "zh-CN", "ar", "fr", "ru", "es"),
                permissions=10,
                widgets=(
                    WidgetDescriptor(
                        id="open",
                        kind="link",
                        title={"en": "Tracker home", "zh_CN": "Tracker 首页"},
                        url="https://tracker.example/",
                    ),
                ),
                web="https://tracker.example",
                source="https://github.com/rhosocial/python-github-actions-tracker",
                license="MIT",
            ),
            AppCard(
                url="https://broken.example",
                error="manifest: connection refused",
            ),
        )


class PreviewAssistant:
    """One assistant panel carrying a part of every kind the console renders."""

    @classmethod
    def parts(cls) -> tuple[MessagePart, ...]:
        return (
            UITextPart(id="ui-text-1", text="Two applications answered; one did not."),
            UIFormPart(
                id="ui-form-1",
                title="Invite an operator",
                fields=(UIField("email", "Email", "text"), UIField("note", "Note", "textarea")),
                submit_label="Invite",
                action="/assistant",
            ),
            UIConfirmPart(
                id="ui-confirm-1",
                prompt="Drop the auditor role?",
                confirm_label="Drop",
                cancel_label="Cancel",
                action="/assistant",
            ),
            UIChoicePart(
                id="ui-choice-1",
                prompt="Which realm?",
                options=(UIOption("console", "Console"), UIOption("tracker", "Tracker")),
                action="/assistant",
            ),
            UIDiffPart(id="ui-diff-1", label="audit.html", before="Old label", after="New label"),
            UITablePart(
                id="ui-table-1",
                columns=("App", "State"),
                rows=(("ghat", "reachable"), ("broken", "unreachable")),
            ),
            UIErrorPart(
                id="ui-error-1",
                code="registry_unavailable",
                message="The registry did not answer.",
                retryable=True,
            ),
            # Outside the catalogue: the console has no media resolver, so this
            # part is shown as its reference text.
            UIMediaPart(id="ui-media-1", media_id="sha256:1f", alt="Console screenshot"),
            TextPart(id="text-1", text="Step 1: read the registry."),
        )


class PreviewPages:
    """The fixture pages, rendered for one or more locales."""

    def __init__(self) -> None:
        self.settings = ConsoleSettings(admin_scope=ConsolePermissions.ADMIN)
        self.principal = Principal(
            "preview",
            frozenset({ConsolePermissions.ADMIN}),
            claims={"realm_access": {"roles": ["console-admin"]}},
        )
        self.pages = ConsolePages(
            self.settings,
            directory=PreviewDirectory(),
            registry=PreviewRegistry(),
            widgets=WidgetService(),
            identity=PreviewIdentity(),
        )

    async def render(self, out: Path, locales: tuple[str, ...] | None = None) -> list[Path]:
        """Write every page for every locale; returns the files written."""
        chosen = locales or tuple(code for code, _label in self.pages.policy.languages())
        out.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []
        for locale in chosen:
            for name, page in await self._pages(locale):
                target = out / f"{name}.{locale}.html"
                target.write_text(page.body, encoding="utf-8", newline="\n")
                written.append(target)
        return written

    async def _pages(self, locale: str) -> list[tuple[str, Any]]:
        principal = self.principal
        pages = self.pages
        return [
            ("dashboard", await pages.dashboard(principal, locale=locale, url="/")),
            ("apps", await pages.applications(principal, locale=locale, url="/apps")),
            (
                "assistant",
                await pages.assistant(
                    principal,
                    locale=locale,
                    url="/assistant",
                    parts=PreviewAssistant.parts(),
                ),
            ),
            ("users", await pages.users(principal, locale=locale, url="/users")),
            ("roles", await pages.roles(principal, locale=locale, url="/roles")),
            ("groups", await pages.groups(principal, locale=locale, url="/groups")),
            (
                "group",
                await pages.group_detail(1, principal=principal, locale=locale, url="/groups/1"),
            ),
            (
                "permissions",
                await pages.permissions(principal, locale=locale, url="/permissions"),
            ),
            ("audit", await pages.audit(principal, locale=locale, url="/audit")),
            ("accounts", await pages.accounts(principal, locale=locale, url="/accounts")),
            ("forbidden", pages.error(locale=locale, status=403)),
            ("missing", pages.error(locale=locale, status=404)),
        ]
