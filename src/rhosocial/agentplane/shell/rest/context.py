# src/rhosocial/agentplane/shell/rest/context.py

"""Build the protocol-neutral ActionContext from REST request facts."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ...actions import ActionSpec
from ...context import ActionContext
from ...inputs import parse_input


def build_context(
    spec: ActionSpec,
    *,
    credential: str | None,
    raw: Mapping[str, Any] | None,
    method: str,
    path: str,
    client_key: str,
    trace_id: str = "",
    raw_body: bytes = b"",
    headers: Mapping[str, str] | None = None,
) -> ActionContext:
    input_value: Any = raw
    if spec.input is not None:
        input_value = parse_input(spec.input, raw or {})
    ctx = ActionContext(input=input_value, credential=credential, trace_id=trace_id)
    ctx.transport["name"] = "rest"
    ctx.transport["http"] = {
        "method": method,
        "path": path,
        # Callback credentials sign the bytes, so the adapter keeps them.
        "raw_body": raw_body,
        "headers": {key.lower(): value for key, value in (headers or {}).items()},
    }
    ctx.transport["client_key"] = client_key
    return ctx
