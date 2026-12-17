# apps/console/src/rhosocial/agentplane_console/pages.py

"""The console's pages, independent of any web framework.

Everything a page decides -- who may see it, what it renders, which redirect a
visitor gets -- lives here and returns the framework's ``Page`` envelope. The
``fastapi.py`` adapter turns that into a response; a Flask or async CLI adapter
would turn the same value into its own. No request object and no response class
appears below this line.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from rhosocial.agentplane.security.base import Principal
from rhosocial.agentplane.security.csrf.base import CsrfConfig, check, cookie_header
from rhosocial.agentplane.shell.web.base import Page

from .i18n import DEFAULT_LOCALE, LANGUAGES, Translations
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
        csrf: CsrfConfig | None = None,
    ) -> None:
        self.settings = settings
        self.directory = directory
        self.identity = identity
        self.widgets = widgets or WidgetService()
        self.registry = registry or AppRegistry(settings.apps, ttl_seconds=settings.cache_seconds)
        self.csrf = csrf or CsrfConfig(secure=bool(settings.issuer))
        self._environments: dict[str, Any] = {}

    # --- policy -------------------------------------------------------------

    def is_admin(self, principal: Principal | None) -> bool:
        """A principal may use the console when its token or realm says so."""
        if principal is None:
            return False
        if self.settings.admin_scope and self.settings.admin_scope in principal.scopes:
            return True
        claims = dict(getattr(principal, "claims", None) or {})
        roles = (claims.get("realm_access") or {}).get("roles") or ()
        return bool(self.settings.admin_role) and self.settings.admin_role in roles

    def refuse(self, principal: Principal | None, url: str) -> Page | None:
        """The redirect or refusal a visitor gets, or ``None`` when allowed."""
        if self.is_admin(principal):
            return None
        if principal is None and self.settings.login_url:
            separator = "&" if "?" in self.settings.login_url else "?"
            return Page(
                body="",
                status=303,
                headers={"Location": f"{self.settings.login_url}{separator}next={url}"},
            )
        return self.error(locale=DEFAULT_LOCALE, status=403)

    # --- pages --------------------------------------------------------------

    async def dashboard(
        self,
        principal: Principal | None,
        *,
        locale: str,
        url: str,
        token: str = "",
    ) -> Page:
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        cards = await self.registry.cards()
        highlights = await self.widgets.cards(
            cards,
            locale=locale,
            token=token,
            scopes=getattr(principal, "scopes", frozenset()) if principal else frozenset(),
        )
        return self.render(
            "index.html",
            locale=locale,
            active="/",
            next_path="/",
            counts=await self.counts(),
            cards=cards,
            highlights=highlights,
        )

    async def applications(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        return self.render(
            "apps.html",
            locale=locale,
            active="/apps",
            next_path="/apps",
            cards=await self.registry.cards(),
        )

    async def users(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        rows, roles = await self.organisation()
        return self.render(
            "users.html",
            locale=locale,
            active="/users",
            next_path="/users",
            users=rows,
            roles=roles,
        )

    async def roles(self, principal: Principal | None, *, locale: str, url: str) -> Page:
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        rows, _roles = await self.organisation()
        return self.render(
            "roles.html",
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
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        role = form.get("role", "")
        if self.directory is None or not role:
            return Page(body="", status=303, headers={"Location": "/users"})
        revoke = form.get("action") == "revoke"
        if revoke:
            await self.directory.revoke(user_id, role)
        else:
            await self.directory.assign(user_id, role)
        audit = getattr(self.directory, "audit", None)
        if audit is not None:
            await audit(
                actor_subject=getattr(principal, "subject", None),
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
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        if self.identity is None:
            return self.render(
                "accounts.html",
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
        refused = self.refuse(principal, url)
        if refused is not None:
            return refused
        if not check(self.csrf, method="POST", cookie=csrf_cookie, form=form):
            return Page(body="CSRF token missing or mismatched.", status=403)
        if self.identity is None:
            return Page(body="", status=303, headers={"Location": "/accounts"})
        enabled = form.get("enabled") == "yes"
        await self.identity.set_enabled(user_id, enabled)
        await self.audit(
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
        refused = self.refuse(principal, url)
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
        await self.audit(
            principal,
            action="account.role.revoke" if revoke else "account.role.grant",
            entity_type="account",
            entity_id=f"{user_id}:{role}",
        )
        return Page(body="", status=303, headers={"Location": "/accounts"})

    async def audit(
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
            actor_subject=getattr(principal, "subject", None),
            action=action,
            entity_type=entity_type,
            entity_id=entity_id,
            fallback_path=self.settings.audit_fallback or None,
        )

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

    def render(self, template: str, *, locale: str, next_path: str, **context: Any) -> Page:
        token = self.csrf.issue()
        body = (
            self.environment(locale)
            .get_template(template)
            .render(
                locale=locale,
                languages=LANGUAGES,
                next_path=next_path,
                csrf_field=self.csrf.form_field,
                csrf_token=token,
                **context,
            )
        )
        return Page(
            body=body,
            headers={"Set-Cookie": cookie_header(self.csrf, token)},
        )

    def error(self, *, locale: str, status: int) -> Page:
        body = (
            self.environment(locale)
            .get_template("error.html")
            .render(
                locale=locale,
                languages=LANGUAGES,
                next_path="/",
                status=status,
            )
        )
        return Page(body=body, status=status)

    def environment(self, locale: str) -> Any:
        environment = self._environments.get(locale)
        if environment is None:
            environment = Environment(
                loader=FileSystemLoader(str(TEMPLATES_DIR)),
                autoescape=select_autoescape(["html"]),
            )
            environment.add_extension("jinja2.ext.i18n")
            environment.install_gettext_translations(Translations.load(locale), newstyle=True)
            self._environments[locale] = environment
        return environment
