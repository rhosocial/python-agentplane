# src/rhosocial/agentplane/shell/web/fastapi.py

"""FastAPI web shell (async track). Never imports ``shell/web/flask.py``.

Same responsibilities as the Flask adapter, natively async: delegated pages
and ``spec.web`` actions, CSRF-checked and dispatched through the action's
Surface.
"""

from __future__ import annotations

import inspect
import logging
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, Request, Response
from fastapi.responses import RedirectResponse

from ...application.async_ import AsyncApplication
from ...context import ActionContext
from ...errors import AgentplaneError, ReauthenticationRequired, UnsupportedSurface
from ...security.csrf.base import CsrfConfig, check, cookie_header
from ...surfaces.contract import surface_token
from ...views import render_view
from ..rest.errors import status_for
from .base import Page, error_page, json_page, payload_page
from .delegated_json import step_up_payload, wants_json
from .pages.async_ import AsyncDelegatedPages

if TYPE_CHECKING:
    from jinja2 import Environment

logger = logging.getLogger("rhosocial.agentplane.web.fastapi")


def mount(
    application: AsyncApplication,
    app: FastAPI,
    *,
    delegated: AsyncDelegatedPages | None = None,
    csrf: CsrfConfig | None = None,
    templates: Environment | None = None,
) -> None:
    """Register delegated pages and ``spec.web`` actions on a FastAPI app.

    ``templates`` mirrors the Flask adapter's ``app.jinja_env``: when a
    ``WebBinding`` declares a template that the environment knows, the action's
    payload is rendered through it; otherwise the generic payload page is used.
    """
    if not inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("FastAPI web shell requires an AsyncApplication")

    if delegated is not None:
        mount_delegated_pages(app, delegated)

    config = csrf or CsrfConfig()
    manifest = application.surface_manifest()
    for mounted in application.actions:
        spec = mounted.spec
        contract = manifest.action(spec.id)
        if contract is None:
            continue
        binding = contract.binding("web")
        if binding is None:
            continue
        if binding.stub:
            for method in binding.methods:
                app.add_api_route(
                    binding.path,
                    _make_unsupported_view(spec),
                    methods=[method],
                    name=(
                        f"agentplane_unsupported_web_{surface_token(spec.id)}_" f"{method.lower()}"
                    ),
                    operation_id=(
                        f"agentplane_unsupported_web_{surface_token(spec.id)}_" f"{method.lower()}"
                    ),
                    status_code=501,
                )
            continue
        if spec.web is None:  # pragma: no cover - the manifest is built from the spec
            continue
        app.add_api_route(
            spec.web.path,
            _make_view(application, spec, config, templates),
            methods=[spec.web.method],
            name=f"agentplane_web_{spec.id}",
        )


def _reauthentication(exc: Any, request: Any) -> Response | None:
    """Where to send the browser when a page needs a fresh authentication."""
    from urllib.parse import quote

    target = str((getattr(exc, "details", None) or {}).get("redirect_url") or "")
    if not target:
        return None
    separator = "&" if "?" in target else "?"
    return RedirectResponse(
        f"{target}{separator}next={quote(str(request.url), safe='')}",
        status_code=303,
    )


def _reauthentication_json(exc: Any, request: Any) -> Response | None:
    """The same step-up, answered to a fetch: a URL to assign, not a 303.

    A redirect response would be followed by ``fetch`` and land the browser on
    the consumed one-time URL; handing the script the destination keeps the
    page in place until it chooses to navigate.
    """
    payload = step_up_payload(exc, next_url=str(request.url))
    if not payload.get("redirect"):
        return None
    return _to_response(json_page(payload, status=status_for(exc)))


def mount_delegated_pages(
    app: FastAPI,
    pages: AsyncDelegatedPages,
    *,
    prefix: str | None = None,
) -> None:
    """Register ``GET/POST <prefix>/{token}`` for the delegated pages."""
    base = (prefix or pages.url_prefix).rstrip("/")

    async def view(token: str, request: Request) -> Response:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        return _to_response(await pages.view(token, csrf_cookie=cookie))

    async def decide(token: str, request: Request) -> Response:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        form = await _form(request)
        json_mode = wants_json(request.headers)
        try:
            return _to_response(
                await pages.decide(token, form=form, csrf_cookie=cookie, json_mode=json_mode)
            )
        except ReauthenticationRequired as exc:
            if json_mode:
                answer = _reauthentication_json(exc, request)
                if answer is not None:
                    return answer
            redirect = _reauthentication(exc, request)
            if redirect is not None:
                return redirect
            raise

    async def execute(token: str, request: Request) -> Response:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        form = await _form(request)
        json_mode = wants_json(request.headers)
        try:
            return _to_response(
                await pages.execute(token, form=form, csrf_cookie=cookie, json_mode=json_mode)
            )
        except ReauthenticationRequired as exc:
            if json_mode:
                answer = _reauthentication_json(exc, request)
                if answer is not None:
                    return answer
            redirect = _reauthentication(exc, request)
            if redirect is not None:
                return redirect
            raise

    async def result(token: str, request: Request) -> Response:
        return _to_response(await pages.result(token, json_mode=wants_json(request.headers)))

    app.add_api_route(
        f"{base}/{{token}}",
        view,
        methods=["GET"],
        include_in_schema=False,
        name="agentplane_delegated_view",
    )
    app.add_api_route(
        f"{base}/{{token}}",
        decide,
        methods=["POST"],
        include_in_schema=False,
        name="agentplane_delegated_submit",
    )
    app.add_api_route(
        f"{base}/{{token}}/execute",
        execute,
        methods=["POST"],
        include_in_schema=False,
        name="agentplane_delegated_execute",
    )
    app.add_api_route(
        f"{base}/{{token}}/result",
        result,
        methods=["GET"],
        include_in_schema=False,
        name="agentplane_delegated_result",
    )


def _make_view(
    application: AsyncApplication,
    spec: Any,
    config: CsrfConfig,
    templates: Environment | None,
) -> Any:
    async def view(request: Request) -> Response:
        form = await _form(request)
        raw = {**request.query_params, **form, **request.path_params}

        cookie = request.cookies.get(config.cookie_name)
        issued: str | None = None
        if cookie is None:
            issued = config.issue()
            cookie = issued

        if spec.web is not None and spec.web.csrf:
            if not check(
                config,
                method=request.method,
                cookie=cookie,
                header=request.headers.get(config.header_name),
                form=form,
            ):
                return _to_response(Page(body=_forbidden_body(), status=403))

        ctx = ActionContext(input=raw)
        ctx.transport["name"] = "web"
        ctx.transport["http"] = {
            "method": request.method,
            "path": request.url.path,
            "csrf": {
                "cookie": cookie,
                "header": request.headers.get(config.header_name),
                "form": form,
            },
        }
        ctx.transport["client_key"] = request.client.host if request.client else "anonymous"

        try:
            result = await application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            return _to_response(
                payload_page(exc.code, exc.as_dict(), status=status_for(exc)),
            )

        page = _render(spec, result, templates)
        response = _to_response(page)
        if issued is not None:
            response.headers.append("set-cookie", cookie_header(config, issued))
        return response

    return view


def _make_unsupported_view(spec: Any) -> Any:
    """The web stub: an explicit page saying this surface does not carry it."""

    async def view() -> Response:
        exc = UnsupportedSurface(spec.id, "web")
        return _to_response(error_page(exc, status=status_for(exc)))

    return view


async def _form(request: Request) -> dict[str, str]:
    form = await request.form()
    return {key: str(value) for key, value in form.items()}


def _render(spec: Any, result: Any, templates: Environment | None) -> Page:
    payload = render_view(result)
    template = spec.web.template if spec.web is not None else None
    if template and templates is not None and template in templates.list_templates():
        context = dict(payload) if isinstance(payload, dict) else {"data": payload}
        return Page(body=templates.get_template(template).render(**context))
    return payload_page(spec.id, payload)


def _forbidden_body() -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<title>forbidden</title></head><body><h1>forbidden</h1>"
        "<p>CSRF token missing or mismatched.</p></body></html>"
    )


def _to_response(page: Page) -> Response:
    return Response(
        content=page.body,
        status_code=page.status,
        headers=dict(page.headers),
        media_type=page.content_type,
    )
