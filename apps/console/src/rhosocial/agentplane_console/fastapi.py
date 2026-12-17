# apps/console/src/rhosocial/agentplane_console/fastapi.py

"""The FastAPI adapter for the console's pages.

It does what an adapter does: read the credential, resolve the locale, call the
neutral page object, and turn its ``Page`` into an HTTP response. Another web
framework would get its own module like this one; the pages do not change.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from rhosocial.agentplane.shell.web.base import Page

from .i18n import LOCALE_COOKIE, LocaleChoice
from .pages import ConsolePages
from .registry import AppRegistry
from .settings import ConsoleSettings

STATIC_DIR = Path(__file__).resolve().parent / "static"

#: Paths a machine client may read without a session.
PUBLIC_PATHS = frozenset({"/livez", "/healthz"})


class SecurityHeaders:
    """The report-only content policy every page carries."""

    HEADER = "Content-Security-Policy-Report-Only"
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
        self.identity = identity if identity is not None else self._admin_client()
        self.pages = ConsolePages(
            settings,
            directory=directory,
            registry=registry,
            identity=self.identity,
            csrf=csrf,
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
        return str(request.cookies.get(self.settings.cookie_name) or "")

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
            cookie_name=self.settings.cookie_name,
        )

    def build(self) -> FastAPI:
        app = FastAPI(title="agentplane console", docs_url=None, redoc_url=None)
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

        @app.middleware("http")
        async def attach_context(request: Request, call_next: Any) -> Any:
            public = request.url.path in PUBLIC_PATHS
            request.state.principal = None if public else await self._resolve(request)
            request.state.locale = LocaleChoice.resolve(
                request.cookies.get(LOCALE_COOKIE), request.headers.get("accept-language")
            )
            return await call_next(request)

        app.add_middleware(SecurityHeaders)

        @app.get("/locale/{code}", include_in_schema=False)
        async def switch_locale(code: str, request: Request) -> Any:
            target = str(request.query_params.get("next") or "/")
            response = RedirectResponse(target, status_code=303)
            response.set_cookie(
                LOCALE_COOKIE,
                LocaleChoice.normalize(code) or "en",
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


def create_app(settings: ConsoleSettings | None = None, **kwargs: Any) -> FastAPI:
    """The factory uvicorn points at; the entry point owns the services."""
    return FastApiConsole(settings or ConsoleSettings.from_env(), **kwargs).build()
