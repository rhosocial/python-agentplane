# src/rhosocial/agentplane/shell/rest/flask.py

"""Flask REST shell (sync track).

Never imports ``shell/rest/fastapi.py`` and never calls an AsyncApplication.
"""

from __future__ import annotations

import inspect
import logging
import re
from collections.abc import Callable, Mapping
from typing import Any

from flask import Flask, jsonify, request
from flask.typing import ResponseReturnValue

from ...application.sync import Application
from ...errors import AgentplaneError, UnsupportedSurface, ValidationError
from ...surfaces.contract import surface_token
from .context import build_context
from .errors import error_payload, headers_for, status_for
from .probes import HEALTH_PATHS, live_payload, readiness_payload, ready_payload
from .render import to_payload

logger = logging.getLogger("rhosocial.agentplane.rest.flask")

_PATH_PARAM = re.compile(r"{([a-zA-Z_][a-zA-Z0-9_]*)}")
_PING_BUDGET_SECONDS = 2.0


def mount(
    application: Application,
    app: Flask,
    *,
    probes: bool = True,
    readiness: Callable[[], Mapping[str, Any]] | None = None,
) -> None:
    """Register every ActionSpec with a rest binding as a Flask URL rule.

    An action that is reachable on another surface but has no REST binding is
    registered as an explicit unsupported stub instead of being skipped, so
    the route answers ``unsupported_surface`` (501) rather than 404.
    """
    if inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("Flask shell requires a sync Application, got an async dispatch")

    manifest = application.surface_manifest()
    seen: dict[tuple[str, str], str] = {}
    for mounted in application.actions:
        spec = mounted.spec
        contract = manifest.action(spec.id)
        if contract is None:
            continue
        binding = contract.binding("rest")
        if binding is None:
            continue
        if binding.stub:
            rule = _flask_rule(binding.path)
            for method in binding.methods:
                key = (rule, method)
                if key in seen:
                    raise ValidationError(
                        f"duplicate REST route {method} {rule}",
                        details={"actions": [seen[key], spec.id]},
                    )
                seen[key] = spec.id
            app.add_url_rule(
                rule,
                endpoint=f"agentplane_unsupported_rest_{surface_token(spec.id)}",
                view_func=_make_unsupported_view(spec),
                methods=list(binding.methods),
            )
            continue
        rest = spec.rest
        if rest is None:  # pragma: no cover - the manifest is built from the spec
            raise ValidationError(f"action {spec.id!r} has no rest binding")
        rule = _flask_rule(rest.path)
        method = rest.method
        key = (rule, method)
        if key in seen:
            raise ValidationError(
                f"duplicate REST route {method} {rule}",
                details={"actions": [seen[key], spec.id]},
            )
        seen[key] = spec.id
        app.add_url_rule(
            rule,
            endpoint=f"agentplane_{spec.id}",
            view_func=_make_view(application, spec),
            methods=[method],
        )
    if probes:
        mount_probes(app, application.title, container=application.container, readiness=readiness)


def mount_probes(
    app: Flask,
    title: str,
    *,
    container: Any = None,
    readiness: Callable[[], Mapping[str, Any]] | None = None,
) -> None:
    """Register ``/livez`` (zero I/O) and readiness aliases once.

    ``readiness`` is the application's own report (sync). When given it owns the
    body; the framework only derives the HTTP status. When absent, readiness is
    the default "one bounded ping plus the one-shot schema state".
    """
    existing = {rule.rule for rule in app.url_map.iter_rules()}
    if "/livez" in existing:
        return

    storage = container.real_storage() if container is not None else None
    schema = container.schema_state().as_dict() if container is not None else None

    def live() -> ResponseReturnValue:
        return jsonify(live_payload())

    def ready() -> ResponseReturnValue:
        if readiness is not None:
            ready_now, body = readiness_payload(readiness(), service=title)
            return jsonify(body), 200 if ready_now else 503
        if storage is None:
            return jsonify(ready_payload(service=title, schema=schema))
        try:
            ok = storage.ping(timeout_seconds=_PING_BUDGET_SECONDS)
        except Exception:  # noqa: BLE001 - a probe must answer, never raise
            logger.exception("readiness probe raised")
            ok = False
        state = ready_payload(service=title, schema=schema, storage={"ping": ok})
        state["status"] = "ok" if ok else "unavailable"
        return jsonify(state), 200 if ok else 503, {}

    app.add_url_rule("/livez", endpoint="agentplane_probe_livez", view_func=live, methods=["GET"])
    for path in HEALTH_PATHS[1:]:
        endpoint = "agentplane_probe_" + path.strip("/").replace("/", "_")
        app.add_url_rule(path, endpoint=endpoint, view_func=ready, methods=["GET"])


def _flask_rule(path: str) -> str:
    return _PATH_PARAM.sub(r"<\1>", path)


def _make_view(application: Application, spec: Any) -> Any:
    def view(**path_params: Any) -> ResponseReturnValue:
        try:
            raw = _raw_input(path_params)
            ctx = build_context(
                spec,
                credential=_bearer(),
                raw=raw,
                method=request.method,
                path=request.path,
                client_key=request.remote_addr or "anonymous",
                trace_id=request.headers.get("X-Request-ID", ""),
                raw_body=request.get_data(cache=True),
                headers=dict(request.headers),
            )
        except AgentplaneError as exc:
            return jsonify(error_payload(exc)), status_for(exc), headers_for(exc)
        try:
            result = application.dispatch(spec.id, ctx)
        except AgentplaneError as exc:
            return jsonify(error_payload(exc)), status_for(exc), headers_for(exc)
        except Exception:  # noqa: BLE001 - shell maps unknown failures
            logger.exception("unhandled action failure: %s", spec.id)
            return jsonify(error_payload(RuntimeError("internal"))), 500, {}
        if spec.rest.status == 204:
            return "", 204
        return jsonify(to_payload(result)), spec.rest.status, {}

    return view


def _make_unsupported_view(spec: Any) -> Any:
    """The REST stub: an explicit "this surface does not carry the action"."""

    def view(**path_params: Any) -> ResponseReturnValue:
        exc = UnsupportedSurface(spec.id, "rest")
        return jsonify(error_payload(exc)), status_for(exc), headers_for(exc)

    return view


def _raw_input(path_params: dict[str, Any]) -> dict[str, Any]:
    body = request.get_json(silent=True)
    raw: dict[str, Any] = dict(body) if isinstance(body, dict) else {}
    raw.update(request.args.to_dict())
    raw.update(path_params)
    return raw


def _bearer() -> str | None:
    header = request.headers.get("Authorization", "")
    if not header.lower().startswith("bearer "):
        return None
    return header[7:].strip() or None
