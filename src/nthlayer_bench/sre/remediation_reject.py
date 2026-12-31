"""Reject a remediation proposal and close its case (opensrm-5rjv).

In worker mode respond stops an incident at AWAITING_APPROVAL whenever its
remediation proposes an action (with no safe-action registry wired, the
approval gate is forced). Respond resolves only the cases of incidents that
reach RESOLVED, so a case nobody decides stays open and learn's
retrospective closes it as ``max_age`` at 24 hours. Since opensrm-zcup
respond reads the decision from core; approving is ``remediation_approve``
(opensrm-bjay). What the two share is ``remediation_proposal``.

A reject is an override of the remediation verdict, as respond's
``Coordinator.reject`` treats it:

1. ``POST /verdicts/{remediation id}/override`` with an OverrideEvent:
   ``corrected_action="reject"``, ``reviewer`` the operator, ``reason`` the
   operator's text. Core writes the child ``override-<remediation id>``.
2. ``PUT /cases/{case id}/resolve`` with that child's id as
   ``resolution_id``.

The Bench executes nothing and writes no verdict of its own. An action
already approved is stopped only if respond has not started it. Rulings:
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
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nthlayer_common.api_client import APIResult, CoreAPIClient

from nthlayer_bench.sre.decision_lease import NotSent, NotSentReason, decide_once, when_free
from nthlayer_bench.sre.reasoning_capture import DEFAULT_AUTHOR
from nthlayer_bench.sre.remediation_proposal import (
    SOURCE_SYSTEM,
    Ineligible,
    approved_ids,
    core_reason,
    detail_text,
    is_pending,
    load_case_chain,
    respond_proposal,
)
from nthlayer_bench.sre.thresholds import one_line
from nthlayer_bench.sre.verdict_fields import confidence_of, nonempty_str

CORRECTED_ACTION = "reject"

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
    # Someone has approved the proposal. It may still be rejected, by an
    # operator who knows of the approval [opensrm-o6c5].
    approved: bool = False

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
    REFUSED = "refused"                        # another 4xx, or any other 422: core refused the body, or the lease
    UNREACHABLE = "unreachable"                # override not confirmed: transport or 5xx
    LEASE_UNANSWERED = "lease_unanswered"  # core gave no usable answer about the lease: not sent
    CASE_NOT_RESOLVED = "case_not_resolved"    # override recorded, resolve failed: retry
    CASE_NOT_FOUND = "case_not_found"          # override recorded, core has no such case
    CASE_BUSY = "case_busy"                    # another Bench is deciding: not sent
    CASE_UNREAD = "case_unread"                # core did not show the case again: not sent
    CASE_CHANGED = "case_changed"              # not what the operator was shown: not sent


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
    if is_pending(newest):
        override_recorded = False
    elif _rejected_by_bench(newest):
        override_recorded = True
    else:
        return Ineligible.NOT_PENDING

    service = nonempty_str(newest.get("service")) or nonempty_str(case.get("service"))
    if service is None:
        return Ineligible.NO_SERVICE

    remediation_id = newest["id"]
    return RejectTarget(
        case_id=case_id,
        remediation_id=remediation_id,
        # Core matches the body's decision_id against the verdict's stored
        # one, else the verdict id (nthlayer-core CLAUDE.md rule 7).
        decision_id=nonempty_str(newest.get("decision_id")) or remediation_id,
        service=service,
        proposed_action=proposal.proposed_action,
        target=proposal.target,
        confidence=confidence_of(newest),
        override_recorded=override_recorded,
        approved=any(remediation_id in approved_ids(row) for row in chain),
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
    ``reviewer`` is sent as is: it is the operator as core records them
    (``OperatorIdentity.recorded``).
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


def _is_not_open(result: APIResult) -> bool:
    """Whether core's 422 says the outcome in effect is not open: by its
    code, or for a core before 4.6.0 by a validation_error with no detail
    (its other validation_errors carry one)."""
    if result.error == _NOT_OPEN:
        return True
    return result.error == _LEGACY_NOT_OPEN and detail_text(result.detail) is None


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
        # (validation_error, invalid_json), and core_reason shows why.
        return RejectOutcome.REFUSED
    return RejectOutcome.UNREACHABLE


@dataclass(frozen=True)
class RejectResult:
    """How a reject-and-close attempt ended, and core's word on it."""

    outcome: RejectOutcome
    # Core's ``error`` code and ``detail`` for a REFUSED override, as one
    # escaped line; None for every other outcome.
    core_reason: str | None = None
    # The type of the exception that cut the resolve off, for the log.
    exc: str | None = None
    # CASE_CHANGED only: what the case says now.
    why: Ineligible | None = None
    # CASE_BUSY only, when core said: the end of the other Bench's lease.
    free_at: datetime | None = None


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
            return RejectResult(override_outcome, core_reason(answer))
        if override_outcome is not None:
            return RejectResult(override_outcome)
    try:
        resolved = await client.resolve_case(target.case_id, target.resolution_id)
    except Exception as exc:
        # The override is in core; only the resolve is left to retry.
        return RejectResult(RejectOutcome.CASE_NOT_RESOLVED, exc=type(exc).__name__)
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
    The Bench decides through :func:`reject_once`.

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
        # but not all (httpx.ReadError, RemoteProtocolError). This is the
        # override's, which may have landed.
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
        target.override_recorded, result.core_reason, result.exc,
    )
    return result


async def load_reject_target(
    client: CoreAPIClient,
    case_id: str,
) -> RejectTarget | Ineligible:
    """Read the case and its chain from core and pick the reject target.
    Raises as :func:`load_case_chain` does."""
    case, chain = await load_case_chain(client, case_id)
    return reject_target(case_id, case, chain)


# How a decision that was not sent ends.
_NOT_SENT: dict[NotSentReason, RejectOutcome] = {
    NotSentReason.BUSY: RejectOutcome.CASE_BUSY,
    NotSentReason.CHANGED: RejectOutcome.CASE_CHANGED,
    NotSentReason.UNREAD: RejectOutcome.CASE_UNREAD,
    NotSentReason.UNANSWERED: RejectOutcome.LEASE_UNANSWERED,
    NotSentReason.REFUSED: RejectOutcome.REFUSED,
}


def _not_rejected(unsent: NotSent) -> RejectResult:
    return RejectResult(
        _NOT_SENT[unsent.reason], unsent.core_reason, why=unsent.why, free_at=unsent.free_at)


async def reject_once(
    client: CoreAPIClient,
    target: RejectTarget,
    override: dict[str, Any] | None,
) -> RejectResult:
    """:func:`reject_and_close`, unless another operator is deciding on the
    case or has decided since ``target`` was read [opensrm-o6c5].

    A reject whose override is recorded has only the resolve left: the
    decision is made, so there is nothing to hold the case for.
    """
    if target.override_recorded:
        return await reject_and_close(client, target, override)

    async def changed() -> Ineligible | None:
        now = await load_reject_target(client, target.case_id)
        if isinstance(now, Ineligible):
            return now
        if now.remediation_id != target.remediation_id:
            return Ineligible.NEW_PROPOSAL
        # An override recorded since may be this reject's own, its answer
        # lost: core tells them apart by the body.
        return Ineligible.ALREADY_APPROVED if now.approved and not target.approved else None

    result = await decide_once(client, target.case_id, changed=changed,
                               write=lambda: reject_and_close(client, target, override))
    return _not_rejected(result) if isinstance(result, NotSent) else result


# What the operator is told, per result. Severity is Textual's notify
# severity, kept as plain strings so this module stays Textual-free.
INELIGIBLE_MESSAGES: dict[Ineligible, str] = {
    Ineligible.CASE_NOT_OPEN: "The case is already resolved.",
    Ineligible.NO_RESPOND_VERDICT: "Respond has not acted on this case yet.",
    Ineligible.NOT_REMEDIATION: "Respond's latest step on this case is not a remediation proposal.",
    Ineligible.NO_PROPOSED_ACTION: "The remediation proposes no action to reject.",
    Ineligible.NOT_PENDING: "The remediation proposal is no longer open (resolved, or overridden by someone other than the Bench).",
    Ineligible.NO_SERVICE: "Neither the proposal nor the case names a service; core needs one.",
    Ineligible.ALREADY_APPROVED: "Someone approved the proposal. Press x again to reject it all the same.",
    Ineligible.NEW_PROPOSAL: "Respond has made another proposal since.",
}

OUTCOME_MESSAGES: dict[RejectOutcome, tuple[str, str]] = {
    RejectOutcome.CLOSED: ("information", "Proposal rejected and case closed."),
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
    RejectOutcome.LEASE_UNANSWERED: (
        "error", "Core could not say whether the case is free, so nothing was sent this time."
                 " Press x to try again."),
    RejectOutcome.CASE_BUSY: (
        "warning", "Someone else is deciding on this case right now, so yours was not sent."
                   " Press x to try again."),
    RejectOutcome.CASE_UNREAD: (
        "error", "Could not check the case before deciding, so nothing was sent."
                 " Press x to try again."),
    RejectOutcome.CASE_CHANGED: (
        "warning", "The case changed while you were deciding, so nothing was sent."),
}

# Outcomes a retry may finish: the same override body is replayed (core
# answers an identical replay 200), then the case is resolved.
RETRYABLE = frozenset({
    RejectOutcome.UNREACHABLE, RejectOutcome.CASE_NOT_RESOLVED,
    RejectOutcome.LEASE_UNANSWERED, RejectOutcome.CASE_BUSY, RejectOutcome.CASE_UNREAD})


def outcome_message(result: RejectResult) -> tuple[str, str]:
    """The (severity, text) to show for ``result``: the outcome's message,
    with what the case says now, when it is free again, or core's reason."""
    severity, message = OUTCOME_MESSAGES[result.outcome]
    if result.why:
        message = f"{message} {INELIGIBLE_MESSAGES[result.why]}"
    if result.free_at:
        message = f"{message} {when_free(result.free_at)}"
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
