"""Reject a remediation proposal and close its case (opensrm-5rjv).

In worker mode respond stops an incident at AWAITING_APPROVAL whenever its
remediation proposes an action (with no safe-action registry wired, the
approval gate is forced). Respond resolves only the cases of incidents that
reach RESOLVED, so a case nobody decides stays open and learn's
retrospective closes it as ``max_age`` at 24 hours. Since opensrm-zcup
respond reads the decision from core; approving is ``remediation_approve``
(opensrm-bjay), which shares :func:`respond_proposal` with this module.

A reject is an override of the remediation verdict, as respond's
``Coordinator.reject`` treats it:

1. ``POST /verdicts/{remediation id}/override`` with an OverrideEvent:
   ``corrected_action="reject"``, ``reviewer`` the operator, ``reason`` the
   operator's text. Core writes the child ``override-<remediation id>``.
2. ``PUT /cases/{case id}/resolve`` with that child's id as
   ``resolution_id``.

Nothing is executed and the Bench writes no verdict of its own. Rulings:
opensrm-5rjv, 2026-12-12.

Which cases qualify (:func:`reject_target`): the case is open, and the
newest verdict nthlayer-respond produced on its chain is a remediation
verdict that proposes an action and whose outcome in effect is still
pending. Only respond's verdicts are compared, so an operator note (which
hangs off the same anchor) does not hide the action. One exception: when
that outcome is the Bench's own reject override, a reject failed after the
override landed, and the target is resolve-only (``override_recorded``).
"""
from __future__ import annotations

import enum
import logging
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nthlayer_common.api_client import APIResult, CoreAPIClient

from nthlayer_bench.sre.brief import (
    BriefError,
    _get_anchor,
    _get_case,
    _get_descendants,
)
from nthlayer_bench.sre.reasoning_capture import DEFAULT_AUTHOR, _require_anchor_id
from nthlayer_bench.sre.stamps import UNDATED, parse_stamp
from nthlayer_bench.sre.thresholds import one_line

RESPOND_SYSTEM = "nthlayer-respond"
REMEDIATION = "remediation"
CORRECTED_ACTION = "reject"
SOURCE_SYSTEM = "nthlayer-bench"
# Core case states (pending, leased, resolved); resolve accepts either open one.
OPEN_CASE_STATES = frozenset({"pending", "leased"})
# Core and common's OPEN_FOR_OVERRIDE: the only outcome an override may reverse.
PENDING = "pending"
# How much of core's refusal reason the operator is shown.
_REASON_LIMIT = 200

# Core's 422 for an override whose outcome in effect is not open: its own
# code since nthlayer-core 4.6.0 [opensrm-921s]; before that a
# validation_error with no detail, still read so for an older core.
_NOT_OPEN = "override_not_open"
_LEGACY_NOT_OPEN = "validation_error"
# One line per reject: core_reason is core's words (None unless core
# refused), exc the exception type when the attempt raised (else None).
_LOG_FORMAT = (
    "remediation_reject case_id=%s remediation_id=%s outcome=%s"
    " resolve_only=%s core_reason=%s exc=%s"
)

logger = logging.getLogger(__name__)


def _override_child_id(verdict_id: str) -> str:
    """The child core writes for an override of ``verdict_id``
    (nthlayer-core ``_override_child``)."""
    return f"override-{verdict_id}"


class Ineligible(enum.Enum):
    """Why a case offers no reject action."""

    CASE_NOT_OPEN = "case_not_open"
    NO_RESPOND_VERDICT = "no_respond_verdict"
    NOT_REMEDIATION = "not_remediation"
    NO_PROPOSED_ACTION = "no_proposed_action"
    NOT_PENDING = "not_pending"
    NO_SERVICE = "no_service"
    # Approve only (opensrm-bjay): an approval child already names it.
    ALREADY_APPROVED = "already_approved"


@dataclass(frozen=True)
class RejectTarget:
    """The remediation proposal a case's reject action would override."""

    case_id: str
    remediation_id: str
    decision_id: str
    service: str
    proposed_action: str
    target: str | None
    confidence: float | None
    # The Bench's own reject override is already recorded and only the case
    # resolve is left: a reject that failed halfway (opensrm-5rjv, 2026-12-13).
    override_recorded: bool = False

    @property
    def resolution_id(self) -> str:
        """The override child core writes (``_override_child``)."""
        return _override_child_id(self.remediation_id)


class RejectOutcome(enum.Enum):
    """How a reject-and-close attempt ended."""

    CLOSED = "closed"                          # override recorded, case resolved
    ALREADY_CLOSED = "already_closed"          # override recorded, case already resolved with another id
    OVERRIDE_CONFLICT = "override_conflict"    # 409: a different override already reversed it
    PROPOSAL_NOT_PENDING = "proposal_not_pending"  # 422 not open: see _is_not_open
    VERDICT_NOT_FOUND = "verdict_not_found"    # 404: verdict gone
    REFUSED = "refused"                        # another 4xx, or any other 422 (body refused)
    UNREACHABLE = "unreachable"                # override not confirmed: transport or 5xx
    CASE_NOT_RESOLVED = "case_not_resolved"    # override recorded, resolve failed: retry
    CASE_NOT_FOUND = "case_not_found"          # override recorded, core has no such case


def _str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _recency(verdict: dict) -> tuple[datetime, str]:
    """Order by parsed ``created_at`` (a naive stamp read as UTC, a missing
    or unparseable one oldest), then id, as core orders outcome children."""
    return parse_stamp(verdict.get("created_at")) or UNDATED, verdict["id"]


def _is_remediation(verdict: dict) -> bool:
    subject = verdict.get("subject")
    subject_type = subject.get("type") if isinstance(subject, dict) else None
    return REMEDIATION in (verdict.get("type"), subject_type)


def _is_pending(verdict: dict) -> bool:
    derived = verdict.get("derived")
    if isinstance(derived, dict) and derived.get("reversed") is True:
        return False
    outcome = verdict.get("outcome")
    if outcome is None:
        # common's from_dict reads a verdict with no outcome as pending, and
        # core's override check does the same (nthlayer-core CLAUDE.md rule 3).
        return True
    if not isinstance(outcome, dict):
        return False
    status = outcome.get("status")
    return status is None or status == PENDING


def _rejected_by_bench(verdict: dict) -> bool:
    """True when the verdict's outcome in effect is the Bench's own reject:
    core's ``override-<id>`` child, ``action`` reject, ``source_system``
    nthlayer-bench. Core overlays that child's outcome on the verdict."""
    derived = verdict.get("derived")
    if not isinstance(derived, dict) or derived.get("outcome_in_effect_id") != _override_child_id(verdict["id"]):
        return False
    outcome = verdict.get("outcome")
    override = outcome.get("override") if isinstance(outcome, dict) else None
    return (
        isinstance(override, dict)
        and outcome.get("status") == "overridden"
        and override.get("action") == CORRECTED_ACTION
        and override.get("source_system") == SOURCE_SYSTEM
    )


def _confidence(verdict: dict) -> float | None:
    judgment = verdict.get("judgment")
    value = judgment.get("confidence") if isinstance(judgment, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    value = float(value)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


@dataclass(frozen=True)
class Proposal:
    """Respond's newest remediation verdict on a case, when it proposes an
    action: what both the reject and the approve act on."""

    verdict: dict
    proposed_action: str
    target: str | None


def respond_proposal(case: dict, chain: list[dict]) -> Proposal | Ineligible:
    """The proposal on an open case, whatever its outcome, or why there is
    none. Shared by :func:`reject_target` and the approve
    (``remediation_approve.approve_target``); each judges the outcome."""
    if case.get("state") not in OPEN_CASE_STATES:
        return Ineligible.CASE_NOT_OPEN

    respond = [
        v for v in chain
        if isinstance(v, dict)
        and _str(v.get("id")) is not None
        and isinstance(v.get("producer"), dict)
        and v["producer"].get("system") == RESPOND_SYSTEM
    ]
    if not respond:
        return Ineligible.NO_RESPOND_VERDICT
    newest = max(respond, key=_recency)
    if not _is_remediation(newest):
        return Ineligible.NOT_REMEDIATION

    metadata = newest.get("metadata")
    custom = metadata.get("custom") if isinstance(metadata, dict) else None
    custom = custom if isinstance(custom, dict) else {}
    proposed_action = _str(custom.get("proposed_action"))
    if proposed_action is None:
        return Ineligible.NO_PROPOSED_ACTION
    return Proposal(newest, proposed_action, _str(custom.get("target")))


def reject_target(
    case_id: str, case: dict, chain: list[dict],
) -> RejectTarget | Ineligible:
    """The proposal case ``case_id`` can reject, or why it cannot.

    ``case`` is the case as core returns it; ``chain`` is its verdicts as
    core reads them (anchor and descendants, each with its derived
    outcome), in any order. Rows that are not verdict-shaped are skipped.
    """
    proposal = respond_proposal(case, chain)
    if isinstance(proposal, Ineligible):
        return proposal
    newest = proposal.verdict
    if _is_pending(newest):
        override_recorded = False
    elif _rejected_by_bench(newest):
        override_recorded = True
    else:
        return Ineligible.NOT_PENDING

    service = _str(newest.get("service")) or _str(case.get("service"))
    if service is None:
        return Ineligible.NO_SERVICE

    remediation_id = newest["id"]
    return RejectTarget(
        case_id=case_id,
        remediation_id=remediation_id,
        # Core matches the body's decision_id against the verdict's stored
        # one, else the verdict id (nthlayer-core CLAUDE.md rule 7).
        decision_id=_str(newest.get("decision_id")) or remediation_id,
        service=service,
        proposed_action=proposal.proposed_action,
        target=proposal.target,
        confidence=_confidence(newest),
        override_recorded=override_recorded,
    )


def build_reject_override(
    target: RejectTarget,
    reason: str,
    *,
    now: datetime,
    reviewer: str = DEFAULT_AUTHOR,
) -> dict[str, Any]:
    """The OverrideEvent body for rejecting ``target``.

    Build it once per reject and keep it for retries: core answers an
    identical replay (timestamp included) 200 and a different one 409.
    ``reviewer`` is sent as is: it is the operator as core records them,
    already hashed unless they opted in to plain text (opensrm-mww9).
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    body: dict[str, Any] = {
        "decision_id": target.decision_id,
        "service": target.service,
        "corrected_action": CORRECTED_ACTION,
        "reviewer": reviewer.strip() or DEFAULT_AUTHOR,
        "original_action": target.proposed_action,
        "source_system": SOURCE_SYSTEM,
        "timestamp": now.isoformat(),
    }
    # OverrideEvent turns "" into None; sending None keeps replays identical.
    body["reason"] = reason.strip() or None
    if target.confidence is not None:
        body["confidence_at_decision"] = target.confidence
    return body


def _detail_text(detail: object) -> str | None:
    """Core's ``detail`` as text: a non-empty mapping as ``key=value``
    pairs, a non-empty string as is, anything else None (common's client
    passes any JSON type on). :func:`_override_outcome` and
    :func:`_core_reason` both decide by it, so they cannot disagree."""
    if isinstance(detail, dict) and detail:
        return ", ".join(f"{one_line(k)}={one_line(v)}" for k, v in detail.items())
    if isinstance(detail, str) and detail:
        return detail
    return None


def _is_not_open(result: APIResult) -> bool:
    """Whether core's 422 says the outcome in effect is not open: by its
    code, or for a core before 4.6.0 by a validation_error with no detail
    (its other validation_errors carry one)."""
    if result.error == _NOT_OPEN:
        return True
    return result.error == _LEGACY_NOT_OPEN and _detail_text(result.detail) is None


def _override_outcome(result: APIResult) -> RejectOutcome | None:
    """None when the override is recorded; else why it is not."""
    if result.ok:
        return None
    code = result.status_code
    if code == 409:
        return RejectOutcome.OVERRIDE_CONFLICT
    if code == 422 and _is_not_open(result):
        return RejectOutcome.PROPOSAL_NOT_PENDING
    if code == 404:
        return RejectOutcome.VERDICT_NOT_FOUND
    if 400 <= code < 500:
        # Includes any other 422: core refused the body itself
        # (validation_error, invalid_json), and _core_reason shows why.
        return RejectOutcome.REFUSED
    return RejectOutcome.UNREACHABLE


@dataclass(frozen=True)
class RejectResult:
    """How a reject-and-close attempt ended, and core's word on it."""

    outcome: RejectOutcome
    # Core's ``error`` code and ``detail`` for a REFUSED override, as one
    # escaped line; None for every other outcome.
    core_reason: str | None = None


def _core_reason(result: APIResult) -> str | None:
    """Core's refusal as one escaped, capped line: the ``error`` code, then
    a ``detail`` mapping as ``key=value`` pairs or a ``detail`` string.
    ``error`` is the raw body text when core's answer was not JSON."""
    parts = [result.error] if isinstance(result.error, str) and result.error else []
    detail = _detail_text(result.detail)
    if detail is not None:
        parts.append(detail)
    if not parts:
        return None
    return _capped_one_line(": ".join(parts), _REASON_LIMIT)


def _capped_one_line(text: str, limit: int) -> str:
    """``one_line(text)`` in at most ``limit`` characters, cut between
    escaped characters (never inside an escape like ``\\x1b``) and ended
    with an ellipsis when cut."""
    escaped = one_line(text)
    if len(escaped) <= limit:
        return escaped
    kept: list[str] = []
    used = 0
    for ch in text:
        unit = one_line(ch)
        if used + len(unit) > limit - 1:
            break
        kept.append(unit)
        used += len(unit)
    return "".join(kept) + "…"


async def _reject_and_close(
    client: CoreAPIClient,
    target: RejectTarget,
    override: dict[str, Any] | None,
) -> RejectResult:
    if not target.override_recorded:
        if override is None:
            raise ValueError("an override body is needed unless the override is recorded")
        answer = await client.apply_override(target.remediation_id, override)
        override_outcome = _override_outcome(answer)
        if override_outcome is RejectOutcome.REFUSED:
            return RejectResult(override_outcome, _core_reason(answer))
        if override_outcome is not None:
            return RejectResult(override_outcome)
    resolved = await client.resolve_case(target.case_id, target.resolution_id)
    if resolved.ok:
        return RejectResult(RejectOutcome.CLOSED)
    if resolved.status_code == 409:
        # Core names the resolution the case already has. Ours means an
        # earlier attempt resolved it and only the answer was lost.
        prior = (resolved.detail or {}).get("resolution_id")
        if prior == target.resolution_id:
            return RejectResult(RejectOutcome.CLOSED)
        return RejectResult(RejectOutcome.ALREADY_CLOSED)
    if resolved.status_code == 404:
        # Retrying cannot bring the case back.
        return RejectResult(RejectOutcome.CASE_NOT_FOUND)
    return RejectResult(RejectOutcome.CASE_NOT_RESOLVED)


async def reject_and_close(
    client: CoreAPIClient,
    target: RejectTarget,
    override: dict[str, Any] | None,
) -> RejectResult:
    """Override ``target``'s remediation verdict, then resolve its case.

    With ``target.override_recorded`` the override is already in core and
    only the resolve is sent; ``override`` is ignored and may be None.

    Every outcome is logged, since a toast is all the operator otherwise
    keeps of a write to core: INFO when the case closed cleanly, WARNING
    for anything else.
    """
    try:
        result = await _reject_and_close(client, target, override)
    except Exception as exc:
        # Common's client turns transport errors it knows into results,
        # but not all (httpx.ReadError, RemoteProtocolError). The override
        # may have landed; say so before the worker reports the crash.
        # A ValueError is the caller's missing override body: nothing was
        # sent to core, so there is no write to record.
        if not isinstance(exc, ValueError):
            logger.warning(
                _LOG_FORMAT,
                one_line(target.case_id), one_line(target.remediation_id), "exception",
                target.override_recorded,
                None,  # core_reason: the exception is the client's, not core's words
                type(exc).__name__,  # exc
            )
        raise
    level = logging.INFO if result.outcome is RejectOutcome.CLOSED else logging.WARNING
    logger.log(
        level,
        _LOG_FORMAT,
        one_line(target.case_id), one_line(target.remediation_id), result.outcome.value,
        target.override_recorded, result.core_reason,
        None,  # exc
    )
    return result


async def load_case_chain(
    client: CoreAPIClient,
    case_id: str,
) -> tuple[dict, list[dict]]:
    """Read the case and its chain (anchor, then descendants) from core.

    Raises the brief's errors (CaseNotFoundError, AnchorVerdictMissingError,
    CoreUnreachableError, BriefError) as the brief does.
    """
    case = await _get_case(client, case_id)
    if not isinstance(case, dict):
        raise BriefError(f"get_case returned no case object for {case_id}")
    anchor_id = _require_anchor_id(case, case_id)
    anchor = await _get_anchor(client, anchor_id)
    descendants = await _get_descendants(client, anchor_id)
    if not isinstance(descendants, list):
        raise BriefError(f"get_descendants returned no list for {anchor_id}")
    return case, [anchor, *descendants]


async def load_reject_target(
    client: CoreAPIClient,
    case_id: str,
) -> RejectTarget | Ineligible:
    """Read the case and its chain from core and pick the reject target.
    Raises as :func:`load_case_chain` does."""
    case, chain = await load_case_chain(client, case_id)
    return reject_target(case_id, case, chain)


# What the operator is told, per result. Severity is Textual's notify
# severity, kept as plain strings so this module stays Textual-free.
INELIGIBLE_MESSAGES: dict[Ineligible, str] = {
    Ineligible.CASE_NOT_OPEN: "The case is already resolved.",
    Ineligible.NO_RESPOND_VERDICT: "Respond has not acted on this case yet.",
    Ineligible.NOT_REMEDIATION: "Respond's latest step on this case is not a remediation proposal.",
    Ineligible.NO_PROPOSED_ACTION: "The remediation proposes no action to reject.",
    Ineligible.NOT_PENDING: "The remediation proposal is no longer open (resolved, or overridden by someone other than the Bench).",
    Ineligible.NO_SERVICE: "Neither the proposal nor the case names a service; core needs one.",
    Ineligible.ALREADY_APPROVED: "The proposal is already approved.",
}

OUTCOME_MESSAGES: dict[RejectOutcome, tuple[str, str]] = {
    RejectOutcome.CLOSED: ("information", "Proposal rejected and case closed. Nothing was executed."),
    RejectOutcome.ALREADY_CLOSED: (
        "warning", "Proposal rejected; the case had already been resolved by someone else."),
    RejectOutcome.OVERRIDE_CONFLICT: (
        "warning", "Someone else already overrode this proposal; the case was left open."),
    RejectOutcome.PROPOSAL_NOT_PENDING: (
        "warning", "Core refused: the proposal is no longer open. The case was left open."),
    RejectOutcome.VERDICT_NOT_FOUND: ("error", "Core no longer has the remediation verdict."),
    RejectOutcome.REFUSED: ("error", "Core refused the override. The case was left open."),
    RejectOutcome.UNREACHABLE: (
        "error", "Core did not confirm the override. Press x to retry the same reject."),
    RejectOutcome.CASE_NOT_RESOLVED: (
        "error", "Proposal rejected, but the case was not resolved. Press x to retry."),
    RejectOutcome.CASE_NOT_FOUND: (
        "error", "Proposal rejected, but core no longer has the case to resolve."),
}

# Outcomes a retry may finish: the same override body is replayed (core
# answers an identical replay 200), then the case is resolved.
RETRYABLE = frozenset({RejectOutcome.UNREACHABLE, RejectOutcome.CASE_NOT_RESOLVED})


def outcome_message(result: RejectResult) -> tuple[str, str]:
    """The (severity, text) to show for ``result``: the outcome's message,
    with core's reason added when core gave one."""
    severity, message = OUTCOME_MESSAGES[result.outcome]
    if result.core_reason:
        message = f"{message} Core said: {result.core_reason}"
    return severity, message


def describe_proposal(target: RejectTarget) -> str:
    """One line naming what would be rejected. The action and target are
    the model's words, so control characters are escaped."""
    action, service = one_line(target.proposed_action), one_line(target.service)
    if target.target:
        return f"{action} on {one_line(target.target)} ({service})"
    return f"{action} ({service})"
