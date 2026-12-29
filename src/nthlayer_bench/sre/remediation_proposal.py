"""What the Bench's reject and approve share (opensrm-5rjv, opensrm-bjay).

Both act on the same thing: respond's pending remediation proposal on an
open case (:func:`respond_proposal`, read by :func:`load_case_chain`), and
both report core's refusals the same way (:func:`core_reason`). The reject
is ``remediation_reject``, the approve ``remediation_approve``.
"""
from __future__ import annotations

import enum
from dataclasses import dataclass
from typing import Any
from datetime import datetime

from nthlayer_common.api_client import APIResult, CoreAPIClient

from nthlayer_bench.sre.brief import (
    BriefError,
    _get_anchor,
    _get_case,
    _get_descendants,
)
from nthlayer_bench.sre.reasoning_capture import _require_anchor_id
from nthlayer_bench.sre.stamps import UNDATED, parse_stamp
from nthlayer_bench.sre.thresholds import one_line
from nthlayer_bench.sre.verdict_fields import custom_of, is_from_respond, nonempty_str, own_chain

REMEDIATION = "remediation"
# The producer the Bench writes as.
SOURCE_SYSTEM = "nthlayer-bench"
# Core case states (pending, leased, resolved); resolve accepts either open one.
OPEN_CASE_STATES = frozenset({"pending", "leased"})
# respond's read_decision (nthlayer-workers respond/approval.py).
APPROVAL = "approval"
APPROVE = "approve"
# Core and common's OPEN_FOR_OVERRIDE: the only outcome an override may reverse.
PENDING = "pending"
# How much of core's refusal reason the operator is shown.
REASON_LIMIT = 200


def _recency(verdict: dict) -> tuple[datetime, str]:
    """Order by parsed ``created_at`` (a naive stamp read as UTC, a missing
    or unparseable one oldest), then id, as core orders outcome children."""
    return parse_stamp(verdict.get("created_at")) or UNDATED, verdict["id"]


def is_remediation(verdict: dict) -> bool:
    subject = verdict.get("subject")
    subject_type = subject.get("type") if isinstance(subject, dict) else None
    return REMEDIATION in (verdict.get("type"), subject_type)


def is_pending(verdict: dict) -> bool:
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


def proposed_action(verdict: dict) -> str | None:
    """The action respond proposes in ``verdict``, or None when it is not
    respond's, not a remediation, or names none (an escalation)."""
    if not (is_from_respond(verdict) and is_remediation(verdict)):
        return None
    return nonempty_str(custom_of(verdict).get("proposed_action"))


class Ineligible(enum.Enum):
    """Why a case offers no reject or approve action."""

    CASE_NOT_OPEN = "case_not_open"
    NO_RESPOND_VERDICT = "no_respond_verdict"
    NOT_REMEDIATION = "not_remediation"
    NO_PROPOSED_ACTION = "no_proposed_action"
    NOT_PENDING = "not_pending"
    NO_SERVICE = "no_service"  # reject only: core needs a service for an override
    # An approval child already names it (opensrm-bjay). A reject may still
    # follow; it is refused only when the operator was not told of it.
    ALREADY_APPROVED = "already_approved"
    # Only found when checking again before a write (opensrm-o6c5).
    NEW_PROPOSAL = "new_proposal"


@dataclass(frozen=True)
class Proposal:
    """Respond's newest remediation verdict on a case, when it proposes an
    action: what both the reject and the approve act on."""

    verdict: dict
    proposed_action: str
    target: str | None


def approved_ids(row: Any) -> list[str]:
    """The verdicts ``row`` approves, as respond reads an approval (workers
    ``approval._is_approval_of``): its parents, whoever produced it. Empty
    when it is not an approval."""
    if not isinstance(row, dict) or nonempty_str(row.get("id")) is None:
        return []
    if row.get("type") != APPROVAL:
        return []
    judgment = row.get("judgment")
    if not isinstance(judgment, dict) or judgment.get("action") != APPROVE:
        return []
    parents = row.get("parent_ids")
    return [p for p in parents if isinstance(p, str)] if isinstance(parents, list) else []


def respond_proposal(case: dict, chain: list[dict]) -> Proposal | Ineligible:
    """The proposal on an open case, whatever its outcome, or why there is
    none. Shared by the reject (``remediation_reject.reject_target``) and the approve
    (``remediation_approve.approve_target``); each judges the outcome."""
    if case.get("state") not in OPEN_CASE_STATES:
        return Ineligible.CASE_NOT_OPEN

    respond = [
        v for v in chain
        if isinstance(v, dict)
        and nonempty_str(v.get("id")) is not None
        and is_from_respond(v)
    ]
    if not respond:
        return Ineligible.NO_RESPOND_VERDICT
    newest = max(respond, key=_recency)
    if not is_remediation(newest):
        return Ineligible.NOT_REMEDIATION

    action = proposed_action(newest)
    if action is None:
        return Ineligible.NO_PROPOSED_ACTION
    return Proposal(newest, action, nonempty_str(custom_of(newest).get("target")))


async def load_case_chain(
    client: CoreAPIClient,
    case_id: str,
) -> tuple[dict, list[dict]]:
    """Read the case and its own chain (anchor, then descendants) from core:
    never a proposal made on another case of the same breach.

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
    return case, own_chain(case_id, [anchor, *descendants])


def detail_text(detail: object) -> str | None:
    """Core's ``detail`` as text: a non-empty mapping as ``key=value``
    pairs, a non-empty string as is, anything else None (common's client
    passes any JSON type on). :func:`_override_outcome` and
    :func:`core_reason` both decide by it, so they cannot disagree."""
    if isinstance(detail, dict) and detail:
        return ", ".join(f"{one_line(k)}={one_line(v)}" for k, v in detail.items())
    if isinstance(detail, str) and detail:
        return detail
    return None


def core_reason(result: APIResult) -> str | None:
    """Core's refusal as one escaped, capped line: the ``error`` code, then
    a ``detail`` mapping as ``key=value`` pairs or a ``detail`` string.
    ``error`` is the raw body text when core's answer was not JSON."""
    parts = [result.error] if isinstance(result.error, str) and result.error else []
    detail = detail_text(result.detail)
    if detail is not None:
        parts.append(detail)
    if not parts:
        return None
    return capped_one_line(": ".join(parts), REASON_LIMIT)


def capped_one_line(text: str, limit: int) -> str:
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
