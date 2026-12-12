# src/rhosocial/agentplane/shell/rest/flask.py

"""Flask REST shell (sync track).

Never imports ``shell/rest/fastapi.py`` and never calls an AsyncApplication.
"""

from __future__ import annotations

import inspect
import logging
import re
from typing import Any

from flask import Flask, jsonify, request
from flask.typing import ResponseReturnValue

from ...application.sync import Application
from ...errors import AgentplaneError, ValidationError
from .context import build_context
from .errors import error_payload, headers_for, status_for
from .render import to_payload

logger = logging.getLogger("rhosocial.agentplane.rest.flask")

_PATH_PARAM = re.compile(r"{([a-zA-Z_][a-zA-Z0-9_]*)}")


def mount(application: Application, app: Flask) -> None:
    """Register every ActionSpec with a rest binding as a Flask URL rule."""
    if inspect.iscoroutinefunction(getattr(application, "dispatch", None)):
        raise TypeError("Flask shell requires a sync Application, got an async dispatch")

    seen: dict[tuple[str, str], str] = {}
    for mounted in application.actions:
        spec = mounted.spec
        if "rest" not in spec.surfaces or spec.rest is None:
            continue
        rule = _flask_rule(spec.rest.path)
        method = spec.rest.method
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
        return jsonify(to_payload(result)), spec.rest.status, {}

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
