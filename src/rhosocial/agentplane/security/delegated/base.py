# src/rhosocial/agentplane/security/delegated/base.py

"""Neutral delegated-link models and pure mapping helpers.

A delegated link is a random uuid (uuid4, unguessable), not a signed token: the
web service holds the record and verifies it by lookup. ``subject_binding``
makes redemption require the same subject the link was issued for.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

from ...errors import ValidationError

#: ``target param -> source``. Sources: ``"user"``, ``"scope"``, ``"ctx"`` or a
#: field name carried by the link.
USER = "user"
SCOPE = "scope"
CTX = "ctx"

DEFAULT_TTL_SECONDS = 300
DEFAULT_WAIT_SECONDS = 300
DEFAULT_POLL_INTERVAL = 1.0

#: A failure explanation is bounded: an upstream message must not turn a status
#: row into an unbounded document. Longer text is cut, never rejected.
ERROR_MESSAGE_LIMIT = 512

#: Link lifecycle. ``pending`` is the only decidable state; ``denied`` and
#: ``expired`` are terminal, as are the outcomes of an execution.
STATE_PENDING = "pending"
STATE_APPROVED = "approved"
STATE_DENIED = "denied"
STATE_EXPIRED = "expired"
STATE_EXECUTED = "executed"
STATE_COMPLETED = "completed"
STATE_FAILED = "failed"
STATE_CANCELLED = "cancelled"
STATES = (
    STATE_PENDING,
    STATE_APPROVED,
    STATE_DENIED,
    STATE_EXPIRED,
    STATE_EXECUTED,
    STATE_COMPLETED,
    STATE_FAILED,
    STATE_CANCELLED,
)
#: The only state in which a decision may be recorded.
DECIDABLE = frozenset({STATE_PENDING})
#: States that cannot move anywhere else.
TERMINAL = frozenset({STATE_DENIED, STATE_EXPIRED, STATE_COMPLETED, STATE_FAILED, STATE_CANCELLED})

#: What the person may choose.
DECISION_APPROVE = "approve"
DECISION_DENY = "deny"
DECISIONS = (DECISION_APPROVE, DECISION_DENY)

#: The whole answer vocabulary of a URL elicitation. Each one says only whether
#: the person agreed to open the link -- none of them approves, denies or
#: executes anything.
ELICITATION_ACCEPT = "accept"
ELICITATION_DECLINE = "decline"
ELICITATION_CANCEL = "cancel"
ELICITATION_ACTIONS = (ELICITATION_ACCEPT, ELICITATION_DECLINE, ELICITATION_CANCEL)

#: What the requester may learn after execution.
RESULT_NONE = "none"
RESULT_DECISION = "decision"
RESULT_PAYLOAD = "payload"
RESULT_MODES = (RESULT_NONE, RESULT_DECISION, RESULT_PAYLOAD)

#: Append-only audit vocabulary.
EVENT_CREATED = "created"
EVENT_VIEWED = "viewed"
EVENT_DECIDED = "decided"
EVENT_EXECUTED = "executed"
EVENT_COMPLETED = "completed"
EVENT_FAILED = "failed"
EVENT_CANCELLED = "cancelled"
EVENT_REVOKED = "revoked"
EVENTS = (
    EVENT_CREATED,
    EVENT_VIEWED,
    EVENT_DECIDED,
    EVENT_EXECUTED,
    EVENT_COMPLETED,
    EVENT_FAILED,
    EVENT_CANCELLED,
    EVENT_REVOKED,
)

#: Execution is a separate window from the decision window.
DEFAULT_GRANT_TTL_SECONDS = 600
DEFAULT_RESULT_TTL_SECONDS = 120
DEFAULT_MAX_EXECUTIONS = 1

#: How a link's authority is obtained.
#:
#: ``once`` redeems a one-time token. ``session_window`` keeps the link usable
#: for a bounded time, but every use needs an authenticated session belonging to
#: the bound subject: the token only names the purpose, the identity authorises.
MODE_ONCE = "once"
MODE_SESSION_WINDOW = "session_window"
MODES = (MODE_ONCE, MODE_SESSION_WINDOW)

#: Why a ``claim_use`` was refused, and the state of a single use.
USE_OK = "ok"
USE_NOT_FOUND = "not_found"
USE_WRONG_MODE = "wrong_mode"
USE_EXPIRED = "expired"
USE_REVOKED = "revoked"
USE_SUBJECT_MISMATCH = "subject_mismatch"
USE_EXHAUSTED = "exhausted"
USE_REASONS = (
    USE_OK,
    USE_NOT_FOUND,
    USE_WRONG_MODE,
    USE_EXPIRED,
    USE_REVOKED,
    USE_SUBJECT_MISMATCH,
    USE_EXHAUSTED,
)
USE_STARTED = "started"
USE_COMPLETED = "completed"
USE_FAILED = "failed"
USE_STATES = (USE_STARTED, USE_COMPLETED, USE_FAILED)


#: Reason risk levels, from "just explain" to "the person must weigh this".
RISK_INFO = "info"
RISK_CONSENT = "consent"
RISK_SENSITIVE = "sensitive"
RISKS = (RISK_INFO, RISK_CONSENT, RISK_SENSITIVE)

#: The requester must pick exactly one reason.
EXACTLY_ONE = "exactly_one"
#: The requester may pick several, up to ``max_selected``.
ONE_OR_MORE = "one_or_more"
CARDINALITIES = (EXACTLY_ONE, ONE_OR_MORE)

#: Reject codes carried in ``details["code"]``; stable across shells.
REASON_REQUIRED = "delegation.reason_required"
REASON_UNKNOWN = "delegation.reason_unknown"
REASON_CARDINALITY = "delegation.reason_cardinality"
REASON_DUPLICATE = "delegation.reason_duplicate"


@dataclass(frozen=True)
class ReasonCode:
    """One service-owned reason a person can be shown for an operation.

    The model never writes these labels: it selects a ``code`` and the service
    owns every display string, so a reason cannot be reworded into something
    the deployment did not review.
    """

    code: str
    labels: Mapping[str, str]
    description: str = ""
    risk: str = RISK_INFO

    def __post_init__(self) -> None:
        if not self.code:
            raise ValueError("reason code is required")
        if not self.labels:
            raise ValueError(f"reason {self.code!r} needs at least one label")
        if self.risk not in RISKS:
            raise ValueError(f"reason {self.code!r} has an unknown risk {self.risk!r}")


@dataclass(frozen=True)
class ReasonPolicy:
    """The closed vocabulary one purpose accepts, and how many to select.

    ``select`` is the only gate: empty, unknown, duplicated or over-counted
    selections are rejected with one of the ``REASON_*`` codes, so every caller
    (MCP, REST, a test) gets the same answer.
    """

    codes: Mapping[str, ReasonCode]
    cardinality: str = EXACTLY_ONE
    max_selected: int | None = None
    version: int = 1

    def __post_init__(self) -> None:
        if not self.codes:
            raise ValueError("a reason policy needs at least one code")
        if self.cardinality not in CARDINALITIES:
            raise ValueError(f"unknown reason cardinality {self.cardinality!r}")
        if self.cardinality == EXACTLY_ONE and self.max_selected not in (None, 1):
            raise ValueError("exactly_one cannot have max_selected other than 1")
        if self.max_selected is not None and self.max_selected < 1:
            raise ValueError("max_selected must be positive")
        if self.version < 1:
            raise ValueError("reason catalogue version must be positive")

    def select(self, requested: Sequence[str]) -> tuple[ReasonCode, ...]:
        """Validate a selection and return its codes, or raise ``ValidationError``."""
        codes = list(requested or ())
        if not codes:
            raise ValidationError(
                "a reason code is required",
                details={"code": REASON_REQUIRED, "allowed": tuple(self.codes)},
            )
        if any(not isinstance(code, str) or not code for code in codes):
            raise ValidationError(
                "reason codes must be non-empty strings",
                details={"code": REASON_UNKNOWN, "unknown": [str(code) for code in codes]},
            )
        if len(set(codes)) != len(codes):
            raise ValidationError(
                "the same reason code was given twice",
                details={"code": REASON_DUPLICATE},
            )
        unknown = [code for code in codes if code not in self.codes]
        if unknown:
            raise ValidationError(
                "reason code is not in this purpose's vocabulary",
                details={
                    "code": REASON_UNKNOWN,
                    "unknown": unknown,
                    "allowed": tuple(self.codes),
                },
            )
        if self.cardinality == EXACTLY_ONE and len(codes) != 1:
            raise ValidationError(
                "exactly one reason code is required",
                details={"code": REASON_CARDINALITY, "selected": len(codes)},
            )
        if (
            self.cardinality == ONE_OR_MORE
            and self.max_selected is not None
            and len(codes) > self.max_selected
        ):
            raise ValidationError(
                f"at most {self.max_selected} reason codes may be selected",
                details={"code": REASON_CARDINALITY, "selected": len(codes)},
            )
        return tuple(self.codes[code] for code in codes)


@dataclass(frozen=True)
class DelegationReasons:
    """The reason snapshot a link carries: codes, labels and catalogue version."""

    codes: tuple[str, ...]
    labels: Mapping[str, Mapping[str, str]]
    version: int

    def label(self, locale: str = "en") -> tuple[tuple[str, str], ...]:
        """``(code, label)`` pairs, falling back to English and then the code."""
        pairs = []
        for code in self.codes:
            names = self.labels.get(code) or {}
            pairs.append((code, names.get(locale) or names.get("en") or code))
        return tuple(pairs)


@dataclass(frozen=True)
class UsageEntry:
    """A registered use of a delegated link.

    Says how long a link lives, which action to forward to after verification,
    how to map identity into that action's parameters, and whether the redeemer
    must be the same subject the link was issued for.

    ``mode`` decides where the authority comes from. ``once`` (the default)
    redeems the token exactly once. ``session_window`` keeps the link usable
    until it expires or is revoked, but every use must present the bound
    subject's authenticated session; the token only names the purpose.
    """

    purpose: str
    #: A short human label for the purpose, shown before the link is opened.
    label: str = ""
    ttl_seconds: int = DEFAULT_TTL_SECONDS
    target: str = ""
    param_mapping: Mapping[str, str] = field(default_factory=dict)
    #: A delegated link always names the person it was issued to. Tests may
    #: opt out to exercise framework mechanics; deployed purposes must not.
    subject_binding: bool = True
    #: ``once`` or ``session_window``.
    mode: str = MODE_ONCE
    #: For ``session_window``: how many uses the window allows. ``None`` means
    #: unlimited within the window; the window itself is still bounded by TTL.
    max_uses: int | None = None
    #: The closed reason vocabulary for this purpose, when it has one.
    reasons: ReasonPolicy | None = None
    #: How long the approval may be executed after it is given (``once`` only).
    grant_ttl_seconds: int = DEFAULT_GRANT_TTL_SECONDS
    #: What the requester may learn: nothing, the decision, or a one-time payload.
    result_mode: str = RESULT_NONE
    #: How long a payload result stays readable.
    result_ttl_seconds: int = DEFAULT_RESULT_TTL_SECONDS
    #: How many times one approval may execute (``once`` only).
    max_executions: int = DEFAULT_MAX_EXECUTIONS

    def __post_init__(self) -> None:
        if not self.purpose:
            raise ValueError("usage purpose is required")
        if self.ttl_seconds <= 0:
            raise ValueError("usage ttl_seconds must be positive")
        if self.mode not in MODES:
            raise ValueError(f"unknown usage mode {self.mode!r}")
        if self.mode == MODE_SESSION_WINDOW and not self.subject_binding:
            raise ValueError("session_window links must bind a subject")
        if self.max_uses is not None and self.max_uses < 1:
            raise ValueError("usage max_uses must be at least 1 when set")
        if self.mode == MODE_ONCE and self.max_uses is not None:
            raise ValueError("max_uses belongs to session_window, not once")
        if self.mode == MODE_SESSION_WINDOW:
            if self.grant_ttl_seconds != DEFAULT_GRANT_TTL_SECONDS:
                raise ValueError("session_window has no separate grant window")
            if self.max_executions != DEFAULT_MAX_EXECUTIONS:
                raise ValueError("session_window has no execution budget")
            if self.result_mode != RESULT_NONE:
                raise ValueError("session_window has no terminal result payload")
        if self.grant_ttl_seconds <= 0:
            raise ValueError("usage grant_ttl_seconds must be positive")
        if self.result_mode not in RESULT_MODES:
            raise ValueError(f"unknown result_mode {self.result_mode!r}")
        if self.result_ttl_seconds <= 0:
            raise ValueError("usage result_ttl_seconds must be positive")
        if self.max_executions < 1:
            raise ValueError("usage max_executions must be at least 1")


@dataclass(frozen=True)
class UseClaim:
    """The atomic answer to "may this use proceed right now?"."""

    allowed: bool
    reason: str
    #: Uses left after this claim, or ``None`` when the window is unlimited.
    remaining: int | None = None
    #: Identifier of the use row created by an allowed claim.
    use_id: int | None = None


@dataclass(frozen=True)
class LinkUse:
    """One use of a ``session_window`` link."""

    token: str
    use_id: int
    subject: str
    action: str
    params_digest: str
    state: str
    created_at: datetime
    finished_at: datetime | None = None
    error_code: str | None = None
    error_message: str | None = None


@dataclass(frozen=True)
class DelegatedLink:
    """What ``issue`` returns: an opaque uuid, its URL and expiry.

    Deliberately carries no private fields: this is what may cross the MCP
    channel.
    """

    uuid: str
    url: str
    expires_at: datetime


@dataclass(frozen=True)
class Delegation:
    """Result of ``check``: the pending link plus the data needed to execute it."""

    uuid: str
    purpose: str
    fields: Mapping[str, Any]
    subject: str | None = None
    usage: UsageEntry | None = None
    expires_at: datetime | None = None
    #: The reasons the requester gave, snapshotted when the link was issued.
    reasons: DelegationReasons | None = None
    #: The state the link is in, after the clocks are applied.
    state: str = STATE_PENDING
    #: Who asked for the link (a model or service instance, never the subject).
    requester: str | None = None
    #: When an approval stops being executable.
    grant_expires_at: datetime | None = None
    #: ``none`` / ``decision`` / ``payload``, snapshotted at issue time.
    result_mode: str = RESULT_NONE
    executions: int = 0
    max_executions: int = DEFAULT_MAX_EXECUTIONS
    #: session_window: uses consumed and the window's budget (None = unlimited).
    uses: int = 0
    max_uses: int | None = None
    decided_at: datetime | None = None
    decided_subject: str | None = None
    #: Digest of the parameters the approval covers.
    approved_params_digest: str | None = None


@dataclass(frozen=True)
class DelegationResult:
    """Outcome of ``wait_for``, shaped so an agent knows what to do next."""

    status: str  # completed | timeout | expired | invalid
    data: Any = None


def resolve_reasons(usage: UsageEntry, requested: Sequence[str] | None) -> DelegationReasons | None:
    """Validate ``requested`` against ``usage`` and snapshot the labels.

    A purpose without a vocabulary accepts no reason codes at all: silence is
    not permission, and a model cannot attach free text under a name the
    service never defined.
    """
    codes = tuple(requested or ())
    policy = usage.reasons
    if policy is None:
        if codes:
            raise ValidationError(
                "this purpose has no reason vocabulary",
                details={"code": REASON_UNKNOWN, "unknown": list(codes)},
            )
        return None
    selected = policy.select(codes)
    return DelegationReasons(
        codes=tuple(reason.code for reason in selected),
        labels={reason.code: dict(reason.labels) for reason in selected},
        version=policy.version,
    )


def describe_usage(usage: UsageEntry, locale: str = "en") -> dict[str, Any]:
    """One purpose and its vocabulary, shaped for the catalogue tool.

    The catalogue is a stable read: a caller asks what a purpose accepts
    instead of having the options inlined in a tool schema, where a growing or
    revised vocabulary would force a schema change. Labels are resolved for
    ``locale`` (falling back to English), so the answer stays small.
    """
    policy = usage.reasons
    if policy is None:
        return {"purpose": usage.purpose, "ttl_seconds": usage.ttl_seconds, "reasons": []}
    reasons = []
    for code, reason in policy.codes.items():
        label = reason.labels.get(locale) or reason.labels.get("en") or code
        entry: dict[str, Any] = {"code": code, "label": label, "risk": reason.risk}
        if reason.description:
            entry["description"] = reason.description
        reasons.append(entry)
    return {
        "purpose": usage.purpose,
        "ttl_seconds": usage.ttl_seconds,
        "reason_version": policy.version,
        "reason_cardinality": policy.cardinality,
        "reason_max_selected": policy.max_selected,
        "reasons": reasons,
    }


def derive_state(
    state: str | None,
    *,
    now: datetime,
    link_expires_at: datetime | None = None,
    grant_expires_at: datetime | None = None,
) -> str:
    """The state a link is *in*, given the clocks.

    Expiry is derived, never stored: a pending link past its decision window
    and an approved link past its grant window both read as ``expired``. A row
    written before this vocabulary existed (``redeemed``) is also ``expired``,
    because nothing can decide or execute it any more.
    """
    if state == STATE_PENDING:
        if link_expires_at is not None and now >= link_expires_at:
            return STATE_EXPIRED
        return STATE_PENDING
    if state == STATE_APPROVED:
        if grant_expires_at is not None and now >= grant_expires_at:
            return STATE_EXPIRED
        return STATE_APPROVED
    if state in STATES:
        return state
    return STATE_EXPIRED


def can_decide(state: str, *, now: datetime, link_expires_at: datetime | None) -> bool:
    """Only an unexpired pending link may be decided."""
    return derive_state(state, now=now, link_expires_at=link_expires_at) == STATE_PENDING


def can_execute(
    state: str,
    *,
    now: datetime,
    grant_expires_at: datetime | None,
    executions: int,
    max_executions: int,
) -> bool:
    """An approval executes inside its grant window, up to its declared count."""
    effective = derive_state(state, now=now, grant_expires_at=grant_expires_at)
    return effective == STATE_APPROVED and executions < max_executions


def params_digest(params: Mapping[str, Any]) -> str:
    """A stable digest of the parameters an approval covers."""
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def params_match(approved: Mapping[str, Any] | None, presented: Mapping[str, Any]) -> bool:
    """Whether *presented* is exactly what was approved (no extras either way)."""
    if approved is None:
        return False
    return params_digest(approved) == params_digest(presented)


def actor_requester(ctx: Any) -> str | None:
    """Who asked for the link: a transport-provided requester, else the subject."""
    transport = getattr(ctx, "transport", None) or {}
    resources = getattr(ctx, "resources", None) or {}
    candidates = (
        transport.get("requester"),
        resources.get("requester"),
        transport.get("mcp_client"),
    )
    for candidate in candidates:
        if candidate:
            return str(candidate)
    identity = getattr(ctx, "identity", None)
    subject = getattr(identity, "subject", None) if identity is not None else None
    return str(subject) if subject else None


@dataclass(frozen=True)
class DecisionOutcome:
    """What a decision produced: the new state and the grant it opened."""

    token: str
    state: str
    decision: str
    decided_at: datetime
    grant_expires_at: datetime | None = None


@dataclass(frozen=True)
class ExecutionOutcome:
    """What an execution produced: how many times, and when it started."""

    token: str
    state: str
    executions: int
    started_at: datetime | None = None


@dataclass(frozen=True)
class LinkStatus:
    """The requester's view of a link, bounded by ``result_mode``."""

    token: str
    state: str
    purpose: str
    subject: str | None = None
    requester: str | None = None
    decision: str | None = None
    #: Why an execution failed. ``None`` until a link has failed, and the
    #: semantic code the shell can explain without guessing (`forbidden`,
    #: `validation_error`, ...). A failed link without this would make the
    #: caller go back to the page to learn what to fix.
    error_code: str | None = None
    #: The server-authored explanation for ``error_code``. It is a snapshot of
    #: the failure, not something the client composes; it never carries a
    #: secret, a token or an exception trace.
    error_message: str | None = None
    link_expires_at: datetime | None = None
    grant_expires_at: datetime | None = None
    executions: int = 0
    max_executions: int = DEFAULT_MAX_EXECUTIONS
    result_mode: str = RESULT_NONE
    result_available: bool = False
    result: Any = None
    #: The link's own parameters, as issued. They are what an execution maps.
    fields: Mapping[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        """The public projection, with timestamps as ISO strings."""
        return {
            "token": self.token,
            "state": self.state,
            "purpose": self.purpose,
            "decision": self.decision,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "link_expires_at": (self.link_expires_at.isoformat() if self.link_expires_at else None),
            "grant_expires_at": (
                self.grant_expires_at.isoformat() if self.grant_expires_at else None
            ),
            "executions": self.executions,
            "max_executions": self.max_executions,
            "result_mode": self.result_mode,
            "result_available": self.result_available,
            "result": self.result,
        }


@dataclass(frozen=True)
class DelegationEvent:
    """One append-only line in a link's history."""

    token: str
    event: str
    at: datetime
    actor: str | None = None
    subject: str | None = None
    detail: Mapping[str, Any] | None = None


class Elicitation(Protocol):
    """A client's ability to open a URL on the person's behalf (MCP URL mode).

    The action layer sees only this: whether the client can present a URL, a
    call that asks it to, and a call that reports the out-of-band interaction
    finished. Nothing here decides or executes anything.

    ``session`` names the conversation this capability belongs to, so a later
    tool call in the *same* conversation can be told the interaction ended. It
    is an opaque, process-scoped string: two calls on one MCP session produce
    the same value, two sessions never do, and a restarted process never reuses
    an old one (its sessions are gone anyway). Recording it lets a notification
    reach the client that was actually asked, instead of whichever client asks
    for the outcome first.
    """

    @property
    def session(self) -> str: ...

    @property
    def supports_url(self) -> bool: ...

    async def url(self, message: str, url: str, elicitation_id: str) -> str:
        """Ask the host to present ``url``; return one of ``ELICITATION_ACTIONS``.

        Raises ``ElicitationUnavailable`` when the request has no back channel
        and ``ElicitationInvalidResponse`` when the host answers with anything
        outside the vocabulary. A shell that cannot do it falls back to printing
        the URL; it never treats a missing answer as consent.
        """
        ...

    async def complete(self, elicitation_id: str) -> None: ...


class LinkForwarder(Protocol):
    """Dispatch an approved link into the target action through its Surface."""

    def forward(self, target: str, ctx: Any, params: Mapping[str, Any]) -> Any: ...


class AsyncLinkForwarder(Protocol):
    """Async counterpart; same method name."""

    async def forward(self, target: str, ctx: Any, params: Mapping[str, Any]) -> Any: ...


class DelegatedIssueInput:
    """Input of the issue endpoint: purpose, link fields and reason codes.

    ``reason_codes`` is part of the contract rather than an opaque field: the
    link may only record codes the service defined. Extra fields are carried
    into the link record and never echoed back over the MCP channel (the
    response is only uuid/url/expires_at).
    """

    def __init__(
        self,
        purpose: str,
        fields: Mapping[str, Any],
        reason_codes: Sequence[str] = (),
    ) -> None:
        self.purpose = purpose
        self.fields = dict(fields)
        self.reason_codes = tuple(reason_codes)

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedIssueInput:
        purpose = raw.get("purpose")
        if not purpose:
            raise ValidationError("purpose is required", details={"field": "purpose"})
        fields = {
            key: value for key, value in raw.items() if key not in ("purpose", "reason_codes")
        }
        return cls(str(purpose), fields, _reason_codes(raw.get("reason_codes")))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["purpose"],
            "properties": {
                "purpose": {"type": "string"},
                "reason_codes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "why this link is needed, selected from the purpose's closed "
                        "vocabulary; free text is rejected"
                    ),
                },
            },
            "additionalProperties": True,
        }


def _reason_codes(value: Any) -> tuple[str, ...]:
    """Read ``reason_codes`` as a list of non-empty strings."""
    if value is None:
        return ()
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValidationError(
            "reason_codes must be a list of strings",
            details={"field": "reason_codes"},
        )
    codes = []
    for item in value:
        if not isinstance(item, str) or not item:
            raise ValidationError(
                "reason_codes must be non-empty strings",
                details={"field": "reason_codes"},
            )
        codes.append(item)
    return tuple(codes)


class DelegatedStateInput:
    """Input of the state endpoint: the link uuid."""

    def __init__(self, token: str) -> None:
        self.token = token

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedStateInput:
        token = raw.get("token")
        if not token:
            raise ValidationError("token is required", details={"field": "token"})
        return cls(str(token))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["token"],
            "properties": {"token": {"type": "string"}},
        }


class DelegatedWaitInput:
    """Input of the wait tool: the link uuid plus a bounded timeout."""

    def __init__(self, token: str, timeout: float = DEFAULT_WAIT_SECONDS) -> None:
        self.token = token
        self.timeout = timeout

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedWaitInput:
        token = raw.get("token")
        if not token:
            raise ValidationError("token is required", details={"field": "token"})
        raw_timeout = raw.get("timeout")
        if raw_timeout is None:
            return cls(str(token))
        try:
            timeout = float(raw_timeout)
        except (TypeError, ValueError) as exc:
            raise ValidationError(
                "timeout must be a number of seconds", details={"field": "timeout"}
            ) from exc
        if not math.isfinite(timeout) or timeout < 0:
            raise ValidationError(
                "timeout must be a non-negative number of seconds",
                details={"field": "timeout"},
            )
        return cls(str(token), timeout)

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "required": ["token"],
            "properties": {
                "token": {"type": "string", "description": "delegated link uuid"},
                "timeout": {
                    "type": "number",
                    "minimum": 0,
                    "default": DEFAULT_WAIT_SECONDS,
                    "description": "maximum seconds to wait for redemption",
                },
            },
        }


class DelegatedPurposesInput:
    """Input of the catalogue read: one purpose or all, plus a label locale.

    The catalogue answers "what may I select for this purpose" over the wire,
    so a vocabulary can grow without editing a tool schema.
    """

    def __init__(self, purpose: str | None = None, locale: str = "en") -> None:
        self.purpose = purpose
        self.locale = locale

    @classmethod
    def from_protocol_data(cls, raw: Mapping[str, Any]) -> DelegatedPurposesInput:
        purpose = raw.get("purpose")
        locale = raw.get("locale")
        return cls(str(purpose) if purpose else None, str(locale or "en"))

    @classmethod
    def protocol_schema(cls) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "purpose": {
                    "type": "string",
                    "description": "the purpose to describe; omit for every purpose",
                },
                "locale": {
                    "type": "string",
                    "default": "en",
                    "description": "label language, e.g. en or zh_CN",
                },
            },
        }


def map_params(
    usage: UsageEntry,
    delegation: Delegation,
    ctx: Any,
) -> dict[str, Any]:
    """Map authenticated identity and link fields into target parameters."""
    identity = getattr(ctx, "identity", None)
    subject = delegation.subject or (identity.subject if identity is not None else None)
    scopes = identity.scopes if identity is not None else frozenset()
    kwargs: dict[str, Any] = {}
    for target_name, source in usage.param_mapping.items():
        if source == USER:
            kwargs[target_name] = subject
        elif source == SCOPE:
            kwargs[target_name] = scopes
        elif source == CTX:
            kwargs[target_name] = ctx
        elif source in delegation.fields:
            kwargs[target_name] = delegation.fields[source]
    return kwargs
