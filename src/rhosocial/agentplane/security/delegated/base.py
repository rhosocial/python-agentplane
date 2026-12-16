# src/rhosocial/agentplane/security/delegated/base.py

"""Neutral delegated-link models and pure mapping helpers.

A delegated link is a random uuid (uuid4, unguessable), not a signed token: the
web service holds the record and verifies it by lookup. ``subject_binding``
makes redemption require the same subject the link was issued for.
"""

from __future__ import annotations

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
    """A registered use of a one-time link.

    Says how long a link lives, which action to forward to after verification,
    how to map identity into that action's parameters, and whether the redeemer
    must be the same subject the link was issued for.
    """

    purpose: str
    ttl_seconds: int = DEFAULT_TTL_SECONDS
    target: str = ""
    param_mapping: Mapping[str, str] = field(default_factory=dict)
    subject_binding: bool = False
    #: The closed reason vocabulary for this purpose, when it has one.
    reasons: ReasonPolicy | None = None

    def __post_init__(self) -> None:
        if not self.purpose:
            raise ValueError("usage purpose is required")
        if self.ttl_seconds <= 0:
            raise ValueError("usage ttl_seconds must be positive")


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
    """Result of ``check``/``redeem``: the validated link plus forwarding data."""

    uuid: str
    purpose: str
    fields: Mapping[str, Any]
    subject: str | None = None
    usage: UsageEntry | None = None
    expires_at: datetime | None = None
    #: The reasons the requester gave, snapshotted when the link was issued.
    reasons: DelegationReasons | None = None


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


class LinkForwarder(Protocol):
    """Dispatch the redeemed link into the target action through its Surface."""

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
            key: value
            for key, value in raw.items()
            if key not in ("purpose", "reason_codes")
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
