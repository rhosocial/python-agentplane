# apps/console/src/rhosocial/agentplane_console/pages.py

"""The console's pages, independent of any web framework.

Everything a page decides -- who may see it, what it renders, which redirect a
visitor gets -- lives here and returns the framework's ``Page`` envelope. The
``fastapi.py`` adapter turns that into a response; a Flask or async CLI adapter
would turn the same value into its own. No request object and no response class
appears below this line.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from rhosocial.webui import WebUIAssets

from rhosocial.agentplane.assist import MessagePart
from rhosocial.agentplane.core.locale import LocalePolicy
from rhosocial.agentplane.security.base import Principal
from rhosocial.agentplane.security.csrf.base import CsrfConfig, check, cookie_header
from rhosocial.agentplane.shell.web.base import Page

from .access import AccessPolicy, ConsolePermissions
from .assistant import ConsoleAssistantPanel
from .i18n import ConsoleLocales, Translations
from .registry import AppRegistry
from .settings import ConsoleSettings
from .widgets import WidgetService

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"


class ConsolePages:
    """Render the console from plain values: principal, locale, form, path."""

    def __init__(
        self,
        settings: ConsoleSettings,
        *,
        directory: Any = None,
        registry: AppRegistry | None = None,
        widgets: WidgetService | None = None,
        identity: Any = None,
        access: AccessPolicy | None = None,
        policy: LocalePolicy | None = None,
        csrf: CsrfConfig | None = None,
    ) -> None:
        self.settings = settings
        self.policy = policy or ConsoleLocales.policy(settings)
        self.access = access or AccessPolicy(
            admin_scope=settings.admin_scope, admin_role=settings.admin_role
        )
        self.directory = directory
        self.identity = identity
        self.widgets = widgets or WidgetService()
        self.registry = registry or AppRegistry(settings.apps, ttl_seconds=settings.cache_seconds)
        self.csrf = csrf or CsrfConfig(
            secure=bool(settings.issuer), cookie_name=settings.csrf_cookie
        )
        self._environments: dict[str, Any] = {}

    # --- policy -------------------------------------------------------------

    def is_admin(self, principal: Principal | None) -> bool:
        """A principal may use the console when its token or realm says so."""
        return self.access.is_admin(principal)

    def refuse(
        self,
        principal: Principal | None,
        url: str,
        permission: str = ConsolePermissions.APPS_READ,
    ) -> Page | None:
        """The redirect or refusal a visitor gets, or ``None`` when allowed."""
        if principal is None:
            if self.settings.login_url:
                separator = "&" if "?" in self.settings.login_url else "?"
                return Page(
                    body="",
                    status=303,
                    headers={"Location": f"{self.settings.login_url}{separator}next={url}"},
                )
            return self.error(locale=self.policy.default, status=403)
        if not self.access.can(principal, permission):
            return self.error(locale=self.policy.default, status=403)
        return None

    # --- pages --------------------------------------------------------------

    async def dashboard(
        self,
        principal: Principal | None,
        *,
        locale: str,
        url: str,
        token: str = "",
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.APPS_READ)
        if refused is not None:
            return refused
        cards = await self.registry.cards()
        highlights = await self.widgets.cards(
            cards,
            locale=locale,
            token=token,
            scopes=principal.scopes if principal is not None else frozenset(),
        )
        return self.render(
            "index.html",
            principal=principal,
            locale=locale,
            active="/",
            next_path="/",
            counts=await self.counts(),
            cards=cards,
            highlights=highlights,
        )

    async def applications(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.APPS_READ)
        if refused is not None:
            return refused
        return self.render(
            "apps.html",
            principal=principal,
            locale=locale,
            active="/apps",
            next_path="/apps",
            cards=await self.registry.cards(),
        )

    async def assistant(
        self,
        principal: Principal | None,
        *,
        locale: str,
        url: str,
        parts: Iterable[MessagePart] = (),
    ) -> Page:
        """The assistant panel: the parts it is handed, each rendered as its type."""
        refused = self.refuse(principal, url, ConsolePermissions.APPS_READ)
        if refused is not None:
            return refused
        return self.render(
            "assistant.html",
            principal=principal,
            locale=locale,
            active="/assistant",
            next_path="/assistant",
            panel=ConsoleAssistantPanel.of(parts),
        )

    async def users(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.USERS_READ)
        if refused is not None:
            return refused
        rows, roles = await self.organisation()
        return self.render(
            "users.html",
            principal=principal,
            locale=locale,
            active="/users",
            next_path="/users",
            users=rows,
            roles=roles,
            accounts=await self.accounts_by_subject(),
        )

    async def roles(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.ROLES_READ)
        if refused is not None:
            return refused
        rows, _roles = await self.organisation()
        return self.render(
            "roles.html",
            principal=principal,
            locale=locale,
            active="/roles",
            next_path="/roles",
            roles=rows,
        )

    async def assign_role(
        self,
        user_id: int,
        *,
        principal: Principal | None,
        form: dict[str, str],
        csrf_cookie: str | None,
        locale: str,
        url: str,
    ) -> Page:
        """Add or remove one role; a form post always answers with a redirect."""
        refused = self.refuse(principal, url, ConsolePermissions.USERS_WRITE)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        role = form.get("role", "")
        if self.directory is None or not role:
            return Page(body="", status=303, headers={"Location": "/users"})
        revoke = form.get("action") == "revoke"
        changed = (
            await self.directory.revoke(user_id, role)
            if revoke
            else await self.directory.assign(user_id, role)
        )
        audit = getattr(self.directory, "audit", None)
        if changed and audit is not None:
            await audit(
                actor_subject=principal.subject if principal is not None else None,
                action="role.revoke" if revoke else "role.assign",
                entity_type="user_role",
                entity_id=f"{user_id}:{role}",
                fallback_path=self.settings.audit_fallback or None,
            )
        return Page(body="", status=303, headers={"Location": "/users"})

    async def accounts(
        self,
        principal: Principal | None,
        *,
        locale: str,
        url: str,
        search: str = "",
    ) -> Page:
        """The Keycloak accounts, when administration is configured."""
        refused = self.refuse(principal, url, ConsolePermissions.USERS_READ)
        if refused is not None:
            return refused
        if self.identity is None:
            return self.render(
                "accounts.html",
                principal=principal,
                locale=locale,
                active="/accounts",
                next_path="/accounts",
                identity_ready=False,
                users=(),
                roles=(),
                search=search,
            )
        try:
            users = await self.identity.users(search)
            roles = await self.identity.roles()
        except Exception as exc:  # noqa: BLE001 - the page reports the failure
            return self.render(
                "accounts.html",
                principal=principal,
                locale=locale,
                active="/accounts",
                next_path="/accounts",
                identity_ready=True,
                users=(),
                roles=(),
                search=search,
                error=str(exc)[:240],
            )
        return self.render(
            "accounts.html",
            principal=principal,
            locale=locale,
            next_path="/accounts",
            identity_ready=True,
            users=users,
            roles=roles,
            search=search,
        )

    async def set_account_enabled(
        self,
        user_id: str,
        *,
        principal: Principal | None,
        form: dict[str, str],
        csrf_cookie: str | None,
        locale: str,
        url: str,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.USERS_WRITE)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        if self.identity is None:
            return Page(body="", status=303, headers={"Location": "/accounts"})
        enabled = form.get("enabled") == "yes"
        await self.identity.set_enabled(user_id, enabled)
        await self.record_audit(
            principal,
            action="account.enable" if enabled else "account.disable",
            entity_type="account",
            entity_id=user_id,
        )
        return Page(body="", status=303, headers={"Location": "/accounts"})

    async def set_account_role(
        self,
        user_id: str,
        *,
        principal: Principal | None,
        form: dict[str, str],
        csrf_cookie: str | None,
        locale: str,
        url: str,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.USERS_WRITE)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        role = form.get("role", "")
        if self.identity is None or not role:
            return Page(body="", status=303, headers={"Location": "/accounts"})
        revoke = form.get("action") == "revoke"
        if revoke:
            await self.identity.revoke_role(user_id, role)
        else:
            await self.identity.grant_role(user_id, role)
        await self.record_audit(
            principal,
            action="account.role.revoke" if revoke else "account.role.grant",
            entity_type="account",
            entity_id=f"{user_id}:{role}",
        )
        return Page(body="", status=303, headers={"Location": "/accounts"})

    async def record_audit(
        self,
        principal: Principal | None,
        *,
        action: str,
        entity_type: str,
        entity_id: str,
    ) -> None:
        """Record one operator action through the identity database."""
        recorder = getattr(self.directory, "audit", None)
        if recorder is None:
            return
        await recorder(
            actor_subject=principal.subject if principal is not None else None,
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            fallback_path=self.settings.audit_fallback or None,
        )

    async def groups(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.GROUPS_READ)
        if refused is not None:
            return refused
        rows = await self.group_rows()
        return self.render(
            "groups.html",
            principal=principal,
            locale=locale,
            active="/groups",
            next_path="/groups",
            groups=rows,
        )

    async def group_detail(
        self,
        group_id: int,
        *,
        principal: Principal | None,
        locale: str,
        url: str,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.GROUPS_READ)
        if refused is not None:
            return refused
        rows = await self.group_rows()
        group = next((row for row in rows if row.id == group_id), None)
        if group is None:
            return self.error(locale=locale, status=404)
        members = await self.group_members(group_id)
        users = (await self.organisation())[0]
        return self.render(
            "group.html",
            principal=principal,
            locale=locale,
            active="/groups",
            next_path=f"/groups/{group_id}",
            group=group,
            groups=rows,
            members=members,
            users=users,
        )

    async def permissions(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.ROLES_READ)
        if refused is not None:
            return refused
        return self.render(
            "permissions.html",
            principal=principal,
            locale=locale,
            active="/permissions",
            next_path="/permissions",
            catalog=await self.permission_rows(),
        )

    async def audit(
        self,
        principal: Principal | None,
        *,
        locale: str,
        url: str,
        action: str = "",
        entity_type: str = "",
        limit: int = 100,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.AUDIT_READ)
        if refused is not None:
            return refused
        rows, error = await self.audit_page(action=action, entity_type=entity_type, limit=limit)
        return self.render(
            "audit.html",
            principal=principal,
            locale=locale,
            active="/audit",
            next_path="/audit",
            rows=rows,
            action=action,
            entity_type=entity_type,
            error=error,
        )

    async def add_group_member(
        self,
        group_id: int,
        *,
        principal: Principal | None,
        form: dict[str, str],
        csrf_cookie: str | None,
        locale: str,
        url: str,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.GROUPS_WRITE)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        try:
            user_id = int(form.get("user_id", ""))
        except ValueError:
            return Page(body="", status=303, headers={"Location": f"/groups/{group_id}"})
        if self.directory is not None and await self.directory.add_member(group_id, user_id):
            await self.record_audit(
                principal,
                action="group.member.add",
                entity_type="group_member",
                entity_id=f"{group_id}:{user_id}",
            )
        return Page(body="", status=303, headers={"Location": f"/groups/{group_id}"})

    async def remove_group_member(
        self,
        group_id: int,
        user_id: int,
        *,
        principal: Principal | None,
        form: dict[str, str],
        csrf_cookie: str | None,
        locale: str,
        url: str,
    ) -> Page:
        refused = self.refuse(principal, url, ConsolePermissions.GROUPS_WRITE)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        if self.directory is not None and await self.directory.remove_member(group_id, user_id):
            await self.record_audit(
                principal,
                action="group.member.remove",
                entity_type="group_member",
                entity_id=f"{group_id}:{user_id}",
            )
        return Page(body="", status=303, headers={"Location": f"/groups/{group_id}"})

    # --- values -------------------------------------------------------------

    async def counts(self) -> dict[str, int]:
        if self.directory is None:
            return {}
        try:
            return await self.directory.counts()
        except Exception:  # noqa: BLE001 - the dashboard shows nothing rather than failing
            return {}

    async def organisation(self) -> tuple[tuple[Any, ...], tuple[Any, ...]]:
        if self.directory is None:
            return (), ()
        try:
            return await self.directory.users(), await self.directory.roles()
        except Exception:  # noqa: BLE001 - a page may be empty, not broken
            return (), ()

    async def accounts_by_subject(self) -> dict[str, Any]:
        """Keycloak accounts keyed by subject, when administration is configured."""
        if self.identity is None:
            return {}
        try:
            return {account.id: account for account in await self.identity.users()}
        except Exception:  # noqa: BLE001 - the page shows local identities only
            return {}

    async def group_rows(self) -> tuple[Any, ...]:
        if self.directory is None:
            return ()
        try:
            return await self.directory.groups()
        except Exception:  # noqa: BLE001 - an empty page is not a broken one
            return ()

    async def group_members(self, group_id: int) -> tuple[Any, ...]:
        if self.directory is None:
            return ()
        try:
            return await self.directory.group_members(group_id)
        except Exception:  # noqa: BLE001
            return ()

    async def permission_rows(self) -> tuple[Any, ...]:
        if self.directory is None:
            return ()
        try:
            return await self.directory.permissions()
        except Exception:  # noqa: BLE001
            return ()

    async def audit_page(
        self, *, action: str, entity_type: str, limit: int
    ) -> tuple[tuple[Any, ...], str]:
        if self.directory is None:
            return (), ""
        try:
            return (
                await self.directory.audit_rows(
                    limit=limit, action=action, entity_type=entity_type
                ),
                "",
            )
        except Exception as exc:  # noqa: BLE001 - the page reports the failure
            return (), str(exc)[:240]

    def render(
        self,
        template: str,
        *,
        locale: str,
        next_path: str,
        principal: Principal | None = None,
        **context: Any,
    ) -> Page:
        token = self.csrf.issue()
        resolved = self.policy.resolve(cookie=locale)
        body = (
            self.environment(self.policy.catalog(resolved))
            .get_template(template)
            .render(
                locale=resolved,
                direction=self.policy.direction(resolved),
                switcher=self.policy.switcher(),
                languages=self.policy.languages(),
                next_path=next_path,
                csrf_field=self.csrf.form_field,
                csrf_token=token,
                permissions=self.access.permissions(principal),
                **context,
            )
        )
        return Page(
            body=body,
            headers={"Set-Cookie": cookie_header(self.csrf, token)},
        )

    def error(self, *, locale: str, status: int) -> Page:
        resolved = self.policy.resolve(cookie=locale)
        body = (
            self.environment(self.policy.catalog(resolved))
            .get_template("error.html")
            .render(
                locale=resolved,
                direction=self.policy.direction(resolved),
                switcher=self.policy.switcher(),
                languages=self.policy.languages(),
                next_path="/",
                status=status,
                permissions=frozenset(),
            )
        )
        return Page(body=body, status=status)

    def environment(self, locale: str) -> Any:
        environment = self._environments.get(locale)
        if environment is None:
            environment = Environment(
                loader=FileSystemLoader([str(TEMPLATES_DIR), str(WebUIAssets.macros_directory())]),
                autoescape=select_autoescape(["html"]),
            )
            environment.add_extension("jinja2.ext.i18n")
            environment.install_gettext_translations(Translations.load(locale), newstyle=True)
            self._environments[locale] = environment
        return environment
