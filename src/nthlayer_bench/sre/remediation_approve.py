"""Approve a remediation proposal (opensrm-bjay).

In worker mode respond stops an incident at AWAITING_APPROVAL whenever its
remediation proposes an action. Since opensrm-zcup (nthlayer-workers 5.4.0)
respond reads the human decision from core, as children of the remediation
verdict (workers ``respond/approval.py``, ``read_decision``):

- **Reject** is the Bench's override (``remediation_reject``, opensrm-5rjv).
- **Approve** is a verdict the Bench writes with ``POST /verdicts``:
  ``type`` ``approval``, ``parent_ids`` [the remediation id],
  ``judgment.action`` ``approve``. Respond reads those three, the
  ``producer.system`` (any producer is accepted) and ``created_at``, and
  nothing else. Its subject is ``custom`` with ``ref`` the remediation id:
  common refuses ``approval`` as a subject type. Not an override, because
  core counts every override as a reversal.

Approving runs nothing here and leaves the case open. Respond runs the
action only while its operator switch ``RESPOND_APPROVED_ACTIONS`` is on
(default off), then resolves the case; with it off the proposal keeps
waiting and can still be rejected. A reject wins over an approval in
respond, so a reject written after an approval stops the action as long as
it lands before the run starts.

Which cases qualify (:func:`approve_target`): the reject's proposal
(``respond_proposal``) whose outcome in effect is still pending, i.e. not
reversed and not settled, as both the Bench and respond read it, and that
no approval child names yet. A proposal
the Bench has already rejected is not approvable, even though ``x`` may
still have its resolve left to do.

The approval's id is ``approval-<remediation id>``, as core names its
override child ``override-<id>``. A retry after a lost answer, or a second
operator approving the same proposal, then meets core's 409 ``duplicate``
and never writes a second approval.
"""
from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from nthlayer_common.api_client import APIResult, CoreAPIClient
from nthlayer_common.verdicts import create as verdict_create
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_bench.sre.decision_lease import NotSent, NotSentReason, decide_once, when_free
from nthlayer_bench.sre.reasoning_capture import DEFAULT_AUTHOR
from nthlayer_bench.sre.remediation_proposal import (
    APPROVAL,
    APPROVE,
    PENDING,
    SOURCE_SYSTEM,
    Ineligible,
    approved_ids,
    capped_one_line,
    core_reason,
    is_pending,
    load_case_chain,
    respond_proposal,
)
from nthlayer_bench.sre.thresholds import one_line
from nthlayer_bench.sre.verdict_fields import nonempty_str

# common's VALID_SUBJECT_TYPES has no "approval"; core's own outcome
# children use "custom".
SUBJECT_TYPE = "custom"
# The subject summary is a line, not the reasoning: kept short.
_SUMMARY_LIMIT = 120

_LOG_FORMAT = (
    "remediation_approve case_id=%s remediation_id=%s outcome=%s"
    " core_reason=%s exc=%s"
)

logger = logging.getLogger(__name__)


def approval_id(remediation_id: str) -> str:
    """The id of the Bench's approval of ``remediation_id``."""
    return f"approval-{remediation_id}"


@dataclass(frozen=True)
class ApproveTarget:
    """The remediation proposal a case's approve action would approve."""

    case_id: str
    remediation_id: str
    proposed_action: str
    target: str | None
    # None when neither the proposal nor the case names one; an approval
    # needs none (core requires it only of an override).
    service: str | None


def _respond_reads_pending(verdict: dict) -> bool:
    """Whether respond reads the outcome in effect as pending (workers
    ``approval._outcome_status``): no outcome, or no ``status`` in it, is
    pending; an explicit ``status`` must be ``pending``. Stricter than
    ``is_pending``, which also takes ``{"status": null}`` as pending: an
    approval respond would read as settled must not be offered."""
    outcome = verdict.get("outcome")
    if outcome is None:
        return True
    return isinstance(outcome, dict) and outcome.get("status", PENDING) == PENDING


def approve_target(
    case_id: str, case: dict, chain: list[dict],
) -> ApproveTarget | Ineligible:
    """The proposal case ``case_id`` can approve, or why it cannot.

    ``case`` and ``chain`` are as :func:`reject_target` takes them; core's
    descendants are transitive, so an approval of the remediation verdict
    is in the chain.
    """
    proposal = respond_proposal(case, chain)
    if isinstance(proposal, Ineligible):
        return proposal
    remediation = proposal.verdict
    if not (is_pending(remediation) and _respond_reads_pending(remediation)):
        # Reversed (rejected, by the Bench or anyone) or settled.
        return Ineligible.NOT_PENDING
    remediation_id = remediation["id"]
    if any(remediation_id in approved_ids(row) for row in chain):
        return Ineligible.ALREADY_APPROVED
    return ApproveTarget(
        case_id=case_id,
        remediation_id=remediation_id,
        proposed_action=proposal.proposed_action,
        target=proposal.target,
        service=nonempty_str(remediation.get("service")) or nonempty_str(case.get("service")),
    )


def describe_approval(target: ApproveTarget) -> str:
    """One line naming what would be approved; the model's words escaped."""
    action = one_line(target.proposed_action)
    on = f" on {one_line(target.target)}" if target.target else ""
    service = f" ({one_line(target.service)})" if target.service else ""
    return f"{action}{on}{service}"


def build_approval_verdict(
    target: ApproveTarget,
    reason: str,
    *,
    now: datetime,
    reviewer: str = DEFAULT_AUTHOR,
) -> dict[str, Any]:
    """The approval verdict for ``target``, as the dict ``POST /verdicts``
    takes.

    Build it once per approve and keep it for retries: its id is fixed
    (:func:`approval_id`), so a replay core already holds answers 409.
    ``reviewer`` is the operator as core records them
    (``OperatorIdentity.recorded``), the value a reject sends. ``reason`` is optional.
    """
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    stripped = reason.strip()
    verdict = verdict_create(
        subject={
            "type": SUBJECT_TYPE,
            "ref": target.remediation_id,
            "summary": capped_one_line(
                f"approve {describe_approval(target)}", _SUMMARY_LIMIT),
        },
        judgment={
            "action": APPROVE,
            "confidence": 1.0,
            "reasoning": stripped,
        },
        producer={"system": SOURCE_SYSTEM, "instance": "operator"},
        metadata={"custom": {
            "reviewer": reviewer.strip() or DEFAULT_AUTHOR,
            "proposed_action": target.proposed_action,
            "target": target.target,
            "case_id": target.case_id,
        }},
    )
    verdict.id = approval_id(target.remediation_id)
    verdict.timestamp = now
    verdict.verdict_type = APPROVAL
    verdict.parent_ids = [target.remediation_id]
    verdict.service = target.service
    return to_dict(verdict)


class ApproveOutcome(enum.Enum):
    """How an approve attempt ended."""

    APPROVED = "approved"                  # core stored the approval
    ALREADY_APPROVED = "already_approved"  # 409: core holds this approval's id, or the case shows one
    REFUSED = "refused"                    # another 4xx: core refused the verdict, or the lease
    UNREACHABLE = "unreachable"            # not confirmed: transport or 5xx
    LEASE_UNANSWERED = "lease_unanswered"  # core gave no usable answer about the lease: not sent
    CASE_BUSY = "case_busy"                # another Bench is deciding: not sent
    CASE_UNREAD = "case_unread"            # core did not show the case again: not sent
    CASE_CHANGED = "case_changed"          # no longer approvable: not sent


@dataclass(frozen=True)
class ApproveResult:
    """How an approve attempt ended, and core's word on a refusal."""

    outcome: ApproveOutcome
    core_reason: str | None = None
    # CASE_CHANGED only: what the case says now.
    why: Ineligible | None = None
    # CASE_BUSY only, when core said: the end of the other Bench's lease.
    free_at: datetime | None = None


def _approve_result(answer: APIResult) -> ApproveResult:
    if answer.ok:
        return ApproveResult(ApproveOutcome.APPROVED)
    code = answer.status_code
    if code == 409:
        # The id is fixed per proposal, so this is our earlier attempt
        # whose answer was lost, or another operator's approval.
        return ApproveResult(ApproveOutcome.ALREADY_APPROVED)
    if 400 <= code < 500:
        return ApproveResult(ApproveOutcome.REFUSED, core_reason(answer))
    return ApproveResult(ApproveOutcome.UNREACHABLE)


async def approve(
    client: CoreAPIClient,
    target: ApproveTarget,
    verdict: dict[str, Any],
) -> ApproveResult:
    """Write ``verdict`` (from :func:`build_approval_verdict`) to core. The
    Bench decides through :func:`approve_once`.

    Every outcome is logged: INFO when core stored it, WARNING otherwise.
    """
    try:
        result = _approve_result(await client.submit_verdict(verdict))
    except Exception as exc:
        # Transport errors common's client does not turn into results:
        # the approval may have landed. Say so before the worker reports it.
        logger.warning(
            _LOG_FORMAT,
            one_line(target.case_id), one_line(target.remediation_id), "exception",
            None,  # core_reason
            type(exc).__name__,
        )
        raise
    level = logging.INFO if result.outcome is ApproveOutcome.APPROVED else logging.WARNING
    logger.log(
        level,
        _LOG_FORMAT,
        one_line(target.case_id), one_line(target.remediation_id), result.outcome.value,
        result.core_reason,
        None,  # exc
    )
    return result


async def load_approve_target(
    client: CoreAPIClient,
    case_id: str,
) -> ApproveTarget | Ineligible:
    """Read the case and its chain from core and pick the approve target.
    Raises as ``load_case_chain`` does."""
    case, chain = await load_case_chain(client, case_id)
    return approve_target(case_id, case, chain)


# How a decision that was not sent ends.
_NOT_SENT: dict[NotSentReason, ApproveOutcome] = {
    NotSentReason.BUSY: ApproveOutcome.CASE_BUSY,
    NotSentReason.CHANGED: ApproveOutcome.CASE_CHANGED,
    NotSentReason.UNREAD: ApproveOutcome.CASE_UNREAD,
    NotSentReason.UNANSWERED: ApproveOutcome.LEASE_UNANSWERED,
    NotSentReason.REFUSED: ApproveOutcome.REFUSED,
}


def _not_approved(unsent: NotSent) -> ApproveResult:
    if unsent.why is Ineligible.ALREADY_APPROVED:
        return ApproveResult(ApproveOutcome.ALREADY_APPROVED)
    return ApproveResult(
        _NOT_SENT[unsent.reason], unsent.core_reason, why=unsent.why, free_at=unsent.free_at)


async def approve_once(
    client: CoreAPIClient,
    target: ApproveTarget,
    verdict: dict[str, Any],
) -> ApproveResult:
    """:func:`approve`, unless another operator is deciding on the case or
    has decided since ``target`` was read [opensrm-o6c5]."""
    async def changed() -> Ineligible | None:
        now = await load_approve_target(client, target.case_id)
        if isinstance(now, Ineligible):
            return now
        return None if now.remediation_id == target.remediation_id else Ineligible.NEW_PROPOSAL

    result = await decide_once(client, target.case_id, changed=changed,
                               write=lambda: approve(client, target, verdict))
    return _not_approved(result) if isinstance(result, NotSent) else result


_EFFECT = (
    "Nothing runs from the Bench. Respond runs it only if its approved-actions"
    " switch is on; otherwise the proposal keeps waiting and can still be rejected."
)

# What the operator is told when ``a`` finds nothing to approve. Approve's
# own words: the reject's map speaks of rejecting.
INELIGIBLE_MESSAGES: dict[Ineligible, str] = {
    Ineligible.CASE_NOT_OPEN: "The case is already resolved.",
    Ineligible.NO_RESPOND_VERDICT: "Respond has not acted on this case yet.",
    Ineligible.NOT_REMEDIATION: "Respond's latest step on this case is not a remediation proposal.",
    Ineligible.NO_PROPOSED_ACTION: "The remediation proposes no action to approve.",
    Ineligible.NOT_PENDING: "The remediation proposal is no longer open (rejected, or resolved).",
    Ineligible.NO_SERVICE: "Neither the proposal nor the case names a service.",
    Ineligible.ALREADY_APPROVED: f"The proposal is already approved. {_EFFECT}",
    Ineligible.NEW_PROPOSAL: "Respond has made another proposal since.",
}

OUTCOME_MESSAGES: dict[ApproveOutcome, tuple[str, str]] = {
    ApproveOutcome.APPROVED: ("information", f"Proposal approved. {_EFFECT}"),
    ApproveOutcome.ALREADY_APPROVED: (
        "information", f"The proposal was already approved; nothing new was written. {_EFFECT}"),
    ApproveOutcome.REFUSED: (
        "error", "Core refused the approval. Nothing was written; the proposal still waits"
                 " and can be rejected."),
    ApproveOutcome.UNREACHABLE: (
        "error", "Core did not confirm the approval. Press a to retry the same approval."),
    ApproveOutcome.LEASE_UNANSWERED: (
        "error", "Core could not say whether the case is free, so nothing was sent this time."
                 " Press a to try again."),
    ApproveOutcome.CASE_BUSY: (
        "warning", "Someone else is deciding on this case right now, so yours was not sent."
                   " Press a to try again."),
    ApproveOutcome.CASE_UNREAD: (
        "error", "Could not check the case before deciding, so nothing was sent."
                 " Press a to try again."),
    ApproveOutcome.CASE_CHANGED: (
        "warning", "The case changed while you were deciding, so nothing was sent."),
}

# Outcomes a retry may finish: the same verdict is replayed.
RETRYABLE = frozenset({
    ApproveOutcome.UNREACHABLE, ApproveOutcome.LEASE_UNANSWERED,
    ApproveOutcome.CASE_BUSY, ApproveOutcome.CASE_UNREAD})


def outcome_message(result: ApproveResult) -> tuple[str, str]:
    """The (severity, text) to show for ``result``, with what the case says
    now, when it is free again, or core's reason."""
    severity, message = OUTCOME_MESSAGES[result.outcome]
    if result.why:
        message = f"{message} {INELIGIBLE_MESSAGES[result.why]}"
    if result.free_at:
        message = f"{message} {when_free(result.free_at)}"
    if result.core_reason:
        message = f"{message} Core said: {result.core_reason}"
    return severity, message
