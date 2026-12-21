# src/rhosocial/agentplane/shell/web/flask.py

"""Flask web shell (sync track). Never imports ``shell/web/fastapi.py``.

Mounts two things:
* the framework's delegated confirmation pages (when a ``DelegatedPages`` is
  given) -- SSR forms, CSRF, one-time redemption;
* each application Action declared with ``spec.web`` -- CSRF-checked when
  ``spec.web.csrf`` is true, then dispatched through its Surface.
"""

from __future__ import annotations

import inspect
import logging
from typing import Any

from flask import Flask, Response, redirect, request
from flask.typing import ResponseReturnValue

from ...application.sync import Application
from ...context import ActionContext
from ...errors import AgentplaneError, ReauthenticationRequired, UnsupportedSurface
from ...security.csrf.base import CsrfConfig, check, cookie_header
from ...surfaces.contract import surface_token
from ...views import render_view
from ..rest.errors import status_for
from .base import Page, error_page, json_page, payload_page
from .delegated_json import step_up_payload, wants_json
from .pages.sync import DelegatedPages

logger = logging.getLogger("rhosocial.agentplane.web.flask")


def mount(
    application: Application,
    app: Flask,
    *,
    delegated: DelegatedPages | None = None,
    csrf: CsrfConfig | None = None,
) -> None:
    """Register delegated pages and ``spec.web`` actions on a Flask app."""
    if inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("Flask web shell requires a sync Application")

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
            app.add_url_rule(
                binding.path,
                endpoint=f"agentplane_unsupported_web_{surface_token(spec.id)}",
                view_func=_make_unsupported_view(spec),
                methods=list(binding.methods),
            )
            continue
        if spec.web is None:  # pragma: no cover - the manifest is built from the spec
            continue
        app.add_url_rule(
            spec.web.path,
            endpoint=f"agentplane_web_{spec.id}",
            view_func=_make_view(application, spec, config, app),
            methods=[spec.web.method],
        )


def _reauthentication(exc: Any) -> Any:
    """Where to send the browser when a page needs a fresh authentication."""
    from urllib.parse import quote

    target = str((getattr(exc, "details", None) or {}).get("redirect_url") or "")
    if not target:
        return None
    separator = "&" if "?" in target else "?"
    return redirect(f"{target}{separator}next={quote(str(request.url), safe='')}", code=303)


def _reauthentication_json(exc: Any) -> Any:
    """The same step-up, answered to a fetch: a URL to assign, not a 303."""
    payload = step_up_payload(exc, next_url=str(request.url))
    if not payload.get("redirect"):
        return None
    return _to_response(json_page(payload, status=status_for(exc)))


def _raise(exc: Exception) -> Any:
    raise exc


def mount_delegated_pages(
    app: Flask,
    pages: DelegatedPages,
    *,
    prefix: str | None = None,
) -> None:
    """Register ``GET/POST <prefix>/<token>`` for the delegated pages."""
    base = (prefix or pages.url_prefix).rstrip("/")

    def view(token: str) -> ResponseReturnValue:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        return _to_response(pages.view(token, csrf_cookie=cookie))

    def decide(token: str) -> ResponseReturnValue:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        json_mode = wants_json(request.headers)
        try:
            return _to_response(
                pages.decide(
                    token,
                    form=request.form.to_dict(),
                    csrf_cookie=cookie,
                    json_mode=json_mode,
                )
            )
        except ReauthenticationRequired as exc:
            if json_mode:
                answer = _reauthentication_json(exc)
                if answer is not None:
                    return answer
            return _reauthentication(exc) or _raise(exc)

    def execute(token: str) -> ResponseReturnValue:
        cookie = request.cookies.get(pages.csrf.cookie_name)
        json_mode = wants_json(request.headers)
        try:
            return _to_response(
                pages.execute(
                    token,
                    form=request.form.to_dict(),
                    csrf_cookie=cookie,
                    json_mode=json_mode,
                )
            )
        except ReauthenticationRequired as exc:
            if json_mode:
                answer = _reauthentication_json(exc)
                if answer is not None:
                    return answer
            return _reauthentication(exc) or _raise(exc)

    def result(token: str) -> ResponseReturnValue:
        return _to_response(pages.result(token, json_mode=wants_json(request.headers)))

    app.add_url_rule(
        f"{base}/<token>", endpoint="agentplane_delegated_view", view_func=view, methods=["GET"]
    )
    app.add_url_rule(
        f"{base}/<token>",
        endpoint="agentplane_delegated_submit",
        view_func=decide,
        methods=["POST"],
    )
    app.add_url_rule(
        f"{base}/<token>/execute",
        endpoint="agentplane_delegated_execute",
        view_func=execute,
        methods=["POST"],
    )
    app.add_url_rule(
        f"{base}/<token>/result",
        endpoint="agentplane_delegated_result",
        view_func=result,
        methods=["GET"],
    )


def _make_view(
    application: Application,
    spec: Any,
    config: CsrfConfig,
    app: Flask,
) -> Any:
    def view(**path_params: Any) -> ResponseReturnValue:
        form = request.form.to_dict()
        query = request.args.to_dict()
        raw = {**query, **form, **path_params}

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
                return _to_response(
                    Page(
                        body=_forbidden_body(),
                        status=403,
                    )
                )

        ctx = ActionContext(input=raw)
        ctx.transport["name"] = "web"
        ctx.transport["http"] = {
            "method": request.method,
            "path": request.path,
            "csrf": {
                "cookie": cookie,
                "header": request.headers.get(config.header_name),
                "form": form,
            },
        }
        ctx.transport["client_key"] = request.remote_addr or "anonymous"

        try:
            result = application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            return _to_response(
                payload_page(exc.code, exc.as_dict(), status=status_for(exc)),
            )

        page = _render(app, spec, result)
        response = _to_response(page)
        if issued is not None:
            response.headers.add("Set-Cookie", cookie_header(config, issued))
        return response

    return view


def _make_unsupported_view(spec: Any) -> Any:
    """The web stub: an explicit page saying this surface does not carry it."""

    def view(**path_params: Any) -> ResponseReturnValue:
        exc = UnsupportedSurface(spec.id, "web")
        return _to_response(error_page(exc, status=status_for(exc)))

    return view


def _render(app: Flask, spec: Any, result: Any) -> Page:
    payload = render_view(result)
    template = spec.web.template if spec.web is not None else None
    if template and template in app.jinja_env.list_templates():
        context = dict(payload) if isinstance(payload, dict) else {"data": payload}
        return Page(body=app.jinja_env.get_template(template).render(**context))
    return payload_page(spec.id, payload)


def _forbidden_body() -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<title>forbidden</title></head><body><h1>forbidden</h1>"
        "<p>CSRF token missing or mismatched.</p></body></html>"
    )


def _to_response(page: Page) -> Response:
    return Response(
        page.body,
        status=page.status,
        headers=dict(page.headers),
        content_type=page.content_type,
    )
