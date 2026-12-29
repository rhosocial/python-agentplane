# apps/console/src/rhosocial/agentplane_console/fastapi.py

"""The FastAPI adapter for the console's pages.

It does what an adapter does: read the credential, resolve the locale, call the
neutral page object, and turn its ``Page`` into an HTTP response. Another web
framework would get its own module like this one; the pages do not change.
"""

from __future__ import annotations

import hmac
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from rhosocial.webui import WebUIAssets
from starlette.datastructures import MutableHeaders

from rhosocial.agentplane.security.base import Principal
from rhosocial.agentplane.shell.web.base import Page

from .access import ConsolePermissions
from .api import (
    AppModel,
    AuditModel,
    ChangedModel,
    ConsoleApi,
    GroupModel,
    PermissionModel,
    RoleModel,
    UserModel,
)
from .i18n import LOCALE_COOKIE
from .pages import ConsolePages
from .registry import AppRegistry
from .settings import ConsoleSettings

STATIC_DIR = Path(__file__).resolve().parent / "static"

#: Where the shared rhosocial-webui stylesheets are served from.
WEBUI_PREFIX = "/static/webui"

#: Paths a machine client may read without a session.
PUBLIC_PATHS = frozenset({"/livez", "/healthz"})


class SecurityHeaders:
    """The content policy every page carries."""

    HEADER = "Content-Security-Policy"
    CSP = (
        "default-src 'self'; script-src 'self'; style-src 'self'; "
        "img-src 'self' data:; font-src 'self'; connect-src 'self'; "
        "frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'"
    )

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_header(message: Any) -> None:
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message).setdefault(self.HEADER, self.CSP)
            await send(message)

        await self.app(scope, receive, send_with_header)


class FastApiConsole:
    """Assemble one FastAPI application over the neutral page object."""

    def __init__(
        self,
        settings: ConsoleSettings,
        *,
        directory: Any = None,
        registry: AppRegistry | None = None,
        identity: Any = None,
        identity_resolver: Any = None,
        csrf: Any = None,
    ) -> None:
        self.settings = settings
        self.directory = directory
        self.identity = identity if identity is not None else self._admin_client()
        self.pages = ConsolePages(
            settings,
            directory=directory,
            registry=registry,
            identity=self.identity,
            csrf=csrf,
        )
        self.api = ConsoleApi(
            directory=directory,
            registry=self.pages.registry,
            access=self.pages.access,
            fallback_path=settings.audit_fallback,
        )
        self._resolve = identity_resolver or self._session_resolver()

    def _admin_client(self) -> Any:
        """The Keycloak administration client, when the deployment configured one."""
        if not (self.settings.kc_admin_client_id and self.settings.kc_admin_client_secret):
            return None
        base, realm = self.settings.keycloak()
        if not base or not realm:
            return None
        from .identity import KeycloakAdmin

        return KeycloakAdmin(
            base_url=base,
            realm=realm,
            client_id=self.settings.kc_admin_client_id,
            client_secret=self.settings.kc_admin_client_secret,
        )

    def token(self, request: Any) -> str:
        """The caller's bearer token: explicit header first, then the cookie."""
        header = str(request.headers.get("authorization", "") or "")
        scheme, _, value = header.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        return str(request.cookies.get(self.settings.access_cookie) or "")

    def _session_resolver(self) -> Any:
        """The production resolver: verify the user app's cookie locally."""
        if not self.settings.issuer or not self.settings.audience:

            async def anonymous(request: Any) -> None:
                return None

            return anonymous
        from rhosocial.agentplane.security.keycloak import AsyncKeycloakResolver, KeycloakConfig

        from .session import SessionIdentity

        return SessionIdentity(
            AsyncKeycloakResolver(
                KeycloakConfig(
                    issuer=self.settings.issuer,
                    audience=self.settings.audience,
                )
            ),
            cookie_name=self.settings.access_cookie,
        )

    def require(self, request: Any, permission: str) -> Principal:
        """The principal, or the HTTP error a machine client should see."""
        principal: Principal | None = request.state.principal
        if principal is None:
            raise HTTPException(status_code=401, detail="authentication required")
        if not self.pages.access.can(principal, permission):
            raise HTTPException(status_code=403, detail=f"permission required: {permission}")
        return principal

    def require_snapshot(self, request: Any) -> None:
        """A JWT with ``directory:read``, or the deployment's static token."""
        configured = self.settings.directory_token
        supplied = self.token(request)
        if configured and supplied and hmac.compare_digest(supplied, configured):
            return
        self.require(request, ConsolePermissions.DIRECTORY_READ)

    def build(self) -> FastAPI:
        app = FastAPI(title="agentplane console", docs_url=None, redoc_url=None)
        # Mounted before the console's own directory: Starlette matches mounts
        # in order and "/static" would otherwise swallow "/static/webui/...".
        app.mount(
            WEBUI_PREFIX,
            StaticFiles(directory=str(WebUIAssets.static_directory())),
            name="webui",
        )
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.middleware("http")
        async def attach_context(request: Request, call_next: Any) -> Any:
            public = request.url.path in PUBLIC_PATHS
            request.state.principal = None if public else await self._resolve(request)
            request.state.locale = self.pages.policy.resolve(
                cookie=request.cookies.get(LOCALE_COOKIE),
                accept_language=request.headers.get("accept-language"),
            )
            return await call_next(request)

        app.add_middleware(SecurityHeaders)

        if self.pages.policy.switcher():

            @app.get("/locale/{code}", include_in_schema=False)
            async def switch_locale(code: str, request: Request) -> Any:
                target = str(request.query_params.get("next") or "/")
                if not target.startswith("/") or target.startswith("//"):
                    target = "/"
                response = RedirectResponse(target, status_code=303)
                response.set_cookie(
                    LOCALE_COOKIE,
                    self.pages.policy.match(code) or self.pages.policy.default,
                    path="/",
                    samesite="lax",
                )
                return response

        @app.get("/livez", include_in_schema=False)
        async def livez() -> JSONResponse:
            return JSONResponse({"status": "ok"})

        @app.get("/healthz", include_in_schema=False)
        async def healthz() -> JSONResponse:
            return JSONResponse({"status": "ok"})

        @app.get("/internal/directory/v1/snapshot", response_model=None)
        async def directory_snapshot(
            request: Request,
            since: int = Query(0, ge=0),
            full: bool = False,
        ) -> Any:
            """The control plane's directory contract, for service tokens.

            This is not a page: a business app reads the snapshot with the
            ``directory:read`` scope, applies it to its own projection and never
            asks who a user is again. ``full`` is the operator's way of saying
            "forget my cursor and send everything".
            """
            self.require_snapshot(request)
            snapshot = await self.directory.snapshot(since=0 if full else since)
            return JSONResponse(snapshot.to_dict())

        @app.get("/", response_class=HTMLResponse)
        async def dashboard(request: Request) -> Any:
            return self.respond(
                await self.pages.dashboard(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                    token=self.token(request),
                )
            )

        @app.get("/apps", response_class=HTMLResponse)
        async def applications(request: Request) -> Any:
            return self.respond(
                await self.pages.applications(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/assistant", response_class=HTMLResponse)
        async def assistant(request: Request) -> Any:
            """The assistant panel.

            The console has no assist runtime yet, so the route renders the
            panel's empty state: the page's contract is that it renders the
            parts it is handed, and a deployment that feeds them replaces this
            call rather than the template.
            """
            return self.respond(
                await self.pages.assistant(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/users", response_class=HTMLResponse)
        async def users(request: Request) -> Any:
            return self.respond(
                await self.pages.users(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/roles", response_class=HTMLResponse)
        async def roles(request: Request) -> Any:
            return self.respond(
                await self.pages.roles(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/api/v1/users", response_model=list[UserModel])
        async def api_users(request: Request) -> Any:
            self.require(request, ConsolePermissions.USERS_READ)
            return await self.api.users()

        @app.get("/api/v1/roles", response_model=list[RoleModel])
        async def api_roles(request: Request) -> Any:
            self.require(request, ConsolePermissions.ROLES_READ)
            return await self.api.roles()

        @app.get("/api/v1/groups", response_model=list[GroupModel])
        async def api_groups(request: Request) -> Any:
            self.require(request, ConsolePermissions.GROUPS_READ)
            return await self.api.groups()

        @app.get("/api/v1/permissions", response_model=list[PermissionModel])
        async def api_permissions(request: Request) -> Any:
            self.require(request, ConsolePermissions.ROLES_READ)
            return await self.api.permissions()

        @app.get("/api/v1/apps", response_model=list[AppModel])
        async def api_apps(request: Request) -> Any:
            self.require(request, ConsolePermissions.APPS_READ)
            return await self.api.apps()

        @app.get("/api/v1/audit", response_model=list[AuditModel])
        async def api_audit(
            request: Request,
            limit: int = Query(100, ge=1, le=500),
            action: str = "",
            entity_type: str = "",
        ) -> Any:
            self.require(request, ConsolePermissions.AUDIT_READ)
            return await self.api.audit(limit=limit, action=action, entity_type=entity_type)

        @app.put("/api/v1/users/{user_id}/roles/{role}", response_model=ChangedModel)
        async def api_assign_role(user_id: int, role: str, request: Request) -> Any:
            principal = self.require(request, ConsolePermissions.USERS_WRITE)
            changed = await self.api.change_role(
                actor_subject=principal.subject,
                user_id=user_id,
                role=role,
                revoke=False,
            )
            return ChangedModel(changed=changed)

        @app.delete("/api/v1/users/{user_id}/roles/{role}", response_model=ChangedModel)
        async def api_revoke_role(user_id: int, role: str, request: Request) -> Any:
            principal = self.require(request, ConsolePermissions.USERS_WRITE)
            changed = await self.api.change_role(
                actor_subject=principal.subject,
                user_id=user_id,
                role=role,
                revoke=True,
            )
            return ChangedModel(changed=changed)

        @app.put("/api/v1/groups/{group_id}/members/{user_id}", response_model=ChangedModel)
        async def api_add_member(group_id: int, user_id: int, request: Request) -> Any:
            principal = self.require(request, ConsolePermissions.GROUPS_WRITE)
            changed = await self.api.change_membership(
                actor_subject=principal.subject,
                group_id=group_id,
                user_id=user_id,
                remove=False,
            )
            return ChangedModel(changed=changed)

        @app.delete("/api/v1/groups/{group_id}/members/{user_id}", response_model=ChangedModel)
        async def api_remove_member(group_id: int, user_id: int, request: Request) -> Any:
            principal = self.require(request, ConsolePermissions.GROUPS_WRITE)
            changed = await self.api.change_membership(
                actor_subject=principal.subject,
                group_id=group_id,
                user_id=user_id,
                remove=True,
            )
            return ChangedModel(changed=changed)

        @app.get("/groups", response_class=HTMLResponse)
        async def groups(request: Request) -> Any:
            return self.respond(
                await self.pages.groups(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/groups/{group_id}", response_class=HTMLResponse)
        async def group_detail(group_id: int, request: Request) -> Any:
            return self.respond(
                await self.pages.group_detail(
                    group_id,
                    principal=request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/permissions", response_class=HTMLResponse)
        async def permissions(request: Request) -> Any:
            return self.respond(
                await self.pages.permissions(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/audit", response_class=HTMLResponse)
        async def audit(request: Request) -> Any:
            try:
                limit = int(request.query_params.get("limit") or "100")
            except ValueError:
                limit = 100
            return self.respond(
                await self.pages.audit(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                    action=str(request.query_params.get("action") or ""),
                    entity_type=str(request.query_params.get("entity_type") or ""),
                    limit=limit,
                )
            )

        @app.post("/groups/{group_id}/members")
        async def add_group_member(group_id: int, request: Request) -> Any:
            form = await request.form()
            return self.respond(
                await self.pages.add_group_member(
                    group_id,
                    principal=request.state.principal,
                    form={key: str(value) for key, value in form.items()},
                    csrf_cookie=request.cookies.get(self.pages.csrf.cookie_name),
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.post("/groups/{group_id}/members/{user_id}")
        async def remove_group_member(group_id: int, user_id: int, request: Request) -> Any:
            form = await request.form()
            return self.respond(
                await self.pages.remove_group_member(
                    group_id,
                    user_id,
                    principal=request.state.principal,
                    form={key: str(value) for key, value in form.items()},
                    csrf_cookie=request.cookies.get(self.pages.csrf.cookie_name),
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.get("/accounts", response_class=HTMLResponse)
        async def accounts(request: Request) -> Any:
            return self.respond(
                await self.pages.accounts(
                    request.state.principal,
                    locale=request.state.locale,
                    url=str(request.url),
                    search=str(request.query_params.get("search") or ""),
                )
            )

        @app.post("/accounts/{user_id}/enabled")
        async def account_enabled(user_id: str, request: Request) -> Any:
            form = await request.form()
            return self.respond(
                await self.pages.set_account_enabled(
                    user_id,
                    principal=request.state.principal,
                    form={key: str(value) for key, value in form.items()},
                    csrf_cookie=request.cookies.get(self.pages.csrf.cookie_name),
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.post("/accounts/{user_id}/roles")
        async def account_role(user_id: str, request: Request) -> Any:
            form = await request.form()
            return self.respond(
                await self.pages.set_account_role(
                    user_id,
                    principal=request.state.principal,
                    form={key: str(value) for key, value in form.items()},
                    csrf_cookie=request.cookies.get(self.pages.csrf.cookie_name),
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        @app.post("/users/{user_id}/roles")
        async def assign_role(user_id: int, request: Request) -> Any:
            form = await request.form()
            return self.respond(
                await self.pages.assign_role(
                    user_id,
                    principal=request.state.principal,
                    form={key: str(value) for key, value in form.items()},
                    csrf_cookie=request.cookies.get(self.pages.csrf.cookie_name),
                    locale=request.state.locale,
                    url=str(request.url),
                )
            )

        return app

    @staticmethod
    def respond(page: Page) -> HTMLResponse:
        """One neutral page as the HTTP response this adapter sends."""
        return HTMLResponse(page.body, status_code=page.status, headers=dict(page.headers))
