# src/rhosocial/agentplane/shell/web/delegated_json.py

"""The JSON answer one delegated submission returns to an in-place fetch.

Both tracks and both web adapters answer with this shape, so a template's
script reads one vocabulary whichever framework served it::

    {
      "state": "completed",      # approved | denied | completed
                                 # failed | expired | invalid
      "decision": "approve",     # the stored decision, or null
      "error_code": null,        # a semantic code, never a trace
      "error_message": null,     # the server's own explanation, verbatim
      "purpose": "update_pat",
      "redirect": null,          # step-up only: where the browser must go
      "csrf_token": null,        # set only when the server rotates it
      "note": null,              # why no payload came back, when that applies
      "result": ...              # only when an execution produced one
    }

The one-time property lives in the store, not here: a submission that has
already been decided answers the *current* state instead of a 410, because the
link's redemption happened on the first request and navigation away from it is
exactly what this contract exists to avoid.

Pure data and pure functions: no framework type, no ``await``, no link uuid, no
token and no exception object crosses this boundary.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

#: What a page script may see. Every value maps to one sentence the template
#: already carries, so the script never invents wording for a server outcome.
STATE_APPROVED = "approved"
STATE_DENIED = "denied"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_EXPIRED = "expired"
STATE_INVALID = "invalid"
PAGE_STATES = (
    STATE_APPROVED,
    STATE_DENIED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_EXPIRED,
    STATE_INVALID,
)

#: Internal link state -> the page vocabulary. ``executed`` is the moment
#: between "the grant was spent" and "the target answered"; it reads as an
#: approval in progress, so a second submit cannot be mistaken for a new one.
_PAGE_STATE_BY_LINK_STATE: dict[str, str] = {
    "approved": STATE_APPROVED,
    "executed": STATE_APPROVED,
    "denied": STATE_DENIED,
    "cancelled": STATE_DENIED,
    "completed": STATE_COMPLETED,
    "failed": STATE_FAILED,
    "expired": STATE_EXPIRED,
}


def page_state(link_state: str | None) -> str:
    """Fold an internal link state onto the page vocabulary.

    A link that is still ``pending`` has no row here: a read of an undecided
    link is refused by the caller with its own code, not reported as a state.
    """
    return _PAGE_STATE_BY_LINK_STATE.get(str(link_state or ""), STATE_INVALID)


def wants_json(headers: Mapping[str, str]) -> bool:
    """Whether a request asked for the machine-readable answer.

    A plain navigation sends ``Accept: text/html,...`` and stays on the HTML
    path; ``fetch`` must ask for JSON explicitly. ``X-Requested-With`` is the
    fallback for a client that cannot set ``Accept``.
    """
    accept = str(headers.get("accept") or "").lower()
    if "application/json" in accept or "+json" in accept:
        return True
    requested_with = str(headers.get("x-requested-with") or "").lower()
    return requested_with == "xmlhttprequest"


def submission_payload(
    *,
    state: str,
    purpose: str | None = None,
    decision: str | None = None,
    error_code: str | None = None,
    error_message: str | None = None,
    redirect: str | None = None,
    csrf_token: str | None = None,
    result: Any = None,
    note: str | None = None,
) -> dict[str, Any]:
    """One answer, with every key present so the script needs no probing."""
    payload: dict[str, Any] = {
        "state": state,
        "decision": decision,
        "error_code": error_code,
        "error_message": error_message,
        "purpose": purpose,
        "redirect": redirect,
        "csrf_token": csrf_token,
        "note": note or None,
    }
    if result is not None:
        payload["result"] = result
    return payload


def step_up_url(exc: Any, next_url: str) -> str:
    """Where the browser must go to satisfy a stronger authentication.

    The provider's URL is the only navigation this flow allows, and the return
    target is the page itself: the decision has not been recorded, so the link
    is still ``pending`` when the person comes back.
    """
    target = str((getattr(exc, "details", None) or {}).get("redirect_url") or "")
    if not target:
        return ""
    separator = "&" if "?" in target else "?"
    return f"{target}{separator}next={quote(str(next_url), safe='')}"


def step_up_payload(
    exc: Any,
    *,
    next_url: str,
    purpose: str | None = None,
) -> dict[str, Any]:
    """The ``failed`` answer that carries a step-up redirect (never a page)."""
    return submission_payload(
        state=STATE_FAILED,
        purpose=purpose,
        error_code=str(getattr(exc, "code", "") or "reauthentication_required"),
        error_message=str(exc),
        redirect=step_up_url(exc, next_url) or None,
    )


def refused_payload(
    *,
    state: str,
    error_code: str,
    error_message: str,
    purpose: str | None = None,
) -> dict[str, Any]:
    """A refusal the server can explain without a link row (CSRF, conflicts)."""
    return submission_payload(
        state=state,
        purpose=purpose,
        error_code=error_code,
        error_message=error_message,
    )
