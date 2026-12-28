"""Post-incident review — chronological timeline + accuracy + worked/improve.

Walks the full verdict chain from ``case.underlying_verdict`` and assembles
a structured ``PostIncidentReview`` covering:

- chronological timeline (asc by ``created_at``)
- worked vs. to-improve classification (from each decision's outcome in
  effect, core's derived read)
- per-verdict accuracy (confidence vs. resolved outcome)

Every field traces to a verdict — no LLM call. Optional action-item
suggestion (inventory §5) is off by default and deferred to a follow-up.

Spec: ``docs/superpowers/specs/2026-04-26-respond-sre-cli-inventory-for-bench.md``
section 5 (post-incident).
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.brief import (
    AnchorVerdictMissingError,
    BriefError,
    CaseNotFoundError,
    CoreUnreachableError,
)
from nthlayer_bench.sre.operator_identity import is_simulator, reviewer_label
from nthlayer_bench.sre.reasoning_capture import is_operator_note
from nthlayer_bench.sre.remediation_approve import APPROVAL
from nthlayer_bench.sre.remediation_proposal import custom_of
from nthlayer_bench.sre.thresholds import one_line, safe_dict

ReviewState = Literal["in_progress", "resolved"]


@dataclass
class TimelineEntry:
    """One row in the chronological timeline."""

    verdict_id: str
    timestamp: str            # ISO 8601 from verdict.created_at
    actor: str                # producer.system, e.g. "nthlayer-respond"
    role: str                 # what the verdict is, e.g. "triage" (_role)
    summary: str              # subject.summary or judgment.reasoning fallback
    confidence: float | None  # judgment.confidence, may be None
    simulator: str | None = None  # who decided, when that is a simulator


@dataclass
class VerdictAccuracy:
    """Accuracy record for a single verdict.

    outcome_status is the status of the outcome core reads in effect for
    the verdict, from its outcome children (opensrm-i0jq), or
    ``overridden`` for a verdict a core before opensrm-9pz6 overrode in
    place (opensrm-jmy.19). The override_* fields carry the operator
    attribution from that outcome's ``override``.
    """

    verdict_id: str
    role: str                  # as TimelineEntry.role
    confidence: float | None   # original verdict's judgment.confidence
    outcome_status: str | None  # confirmed | overridden | partial | superseded | expired
    # Populated only when the outcome in effect is an override carrying an
    # ``override`` (an override child's, or a pre-9pz6 in-place override).
    # All-None for every other outcome.
    override_by: str | None = None
    override_at: str | None = None
    override_action: str | None = None
    override_reasoning: str | None = None
    override_original_action: str | None = None


@dataclass
class PostIncidentReview:
    """Full structured review, ready to render or export."""

    case_id: str
    service: str
    severity: int | None
    state: ReviewState
    duration_minutes: int | None  # case.created_at → latest verdict; None if no chain
    timeline: list[TimelineEntry] = field(default_factory=list)
    worked: list[str] = field(default_factory=list)        # human-readable bullets
    to_improve: list[str] = field(default_factory=list)    # human-readable bullets
    accuracy: list[VerdictAccuracy] = field(default_factory=list)
    # No verdict in the chain carried core's ``derived`` block: a core
    # before 4.2.0 (opensrm-5lo1), against which no decision reads as
    # resolved except a pre-9pz6 in-place override [opensrm-j5fy].
    core_lacks_derived: bool = False


# Shown when ``core_lacks_derived``: the accuracy section would otherwise
# look like an incident with no outcomes yet.
CORE_LACKS_DERIVED_NOTE = (
    "NOTE: core returned no derived outcome read (nthlayer-core before 4.2.0), "
    "so outcomes show as pending. Upgrade core to see them."
)


class PostIncidentError(BriefError):
    """Base class for post-incident errors. Inherits from BriefError so
    the same widget-level catch covers both brief and review surfaces."""


# Re-exports for one-stop import: callers can pull all post-incident
# names plus the shared brief error hierarchy from this single module.
__all__ = [
    "CORE_LACKS_DERIVED_NOTE",
    "PostIncidentReview",
    "ReviewState",
    "TimelineEntry",
    "VerdictAccuracy",
    "PostIncidentError",
    "CaseNotFoundError",
    "AnchorVerdictMissingError",
    "CoreUnreachableError",
    "build_post_incident_review",
    "render_post_incident_review",
]


# ------------------------------------------------------------------ #
# Data fetch (mirrors sre/brief.py shape)                              #
# ------------------------------------------------------------------ #

async def _get_case(client: CoreAPIClient, case_id: str) -> dict:
    result = await client.get_case(case_id)
    if result.ok:
        return result.data
    if result.status_code == 404:
        raise CaseNotFoundError(case_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise PostIncidentError(
        f"get_case failed: {result.error} (status={result.status_code})"
    )


async def _get_anchor(client: CoreAPIClient, anchor_id: str) -> dict:
    result = await client.get_verdict(anchor_id)
    if result.ok:
        return result.data
    if result.status_code == 404:
        raise AnchorVerdictMissingError(anchor_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise PostIncidentError(
        f"get_verdict failed: {result.error} (status={result.status_code})"
    )


async def _get_descendants(client: CoreAPIClient, anchor_id: str) -> list[dict]:
    result = await client.get_descendants(anchor_id)
    if result.ok:
        return result.data or []
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise PostIncidentError(
        f"get_descendants failed: {result.error} (status={result.status_code})"
    )


# ------------------------------------------------------------------ #
# Projections                                                          #
# ------------------------------------------------------------------ #

def _verdict_summary(v: dict) -> str:
    """Single source of truth for the per-verdict display summary.

    ``subject.summary`` first; falls back to ``judgment.reasoning`` if
    summary is missing or empty. Used by both the timeline entry and the
    worked/to-improve classifier so the two surfaces never diverge.
    """
    subject = v.get("subject") or {}
    judgment = v.get("judgment") or {}
    return subject.get("summary") or judgment.get("reasoning", "")


def _role(v: dict) -> str:
    """What ``v`` is: its own ``type``. ``subject.type`` is what it is about,
    which for a breach is ``evaluation`` and for a note ``custom``; it is
    read only from a row with no type."""
    return v.get("type") or (v.get("subject") or {}).get("type", "")


def _is_outcome_resolution(v: dict) -> bool:
    """Whether ``v`` is an outcome child rather than a decision.

    Core 4.2.0 and later serialise the child with common's ``to_dict``, so
    its type is the top-level ``type`` (its ``subject.type`` is ``custom``)
    [opensrm-i0jq]. ``subject.type`` and ``verdict_type`` are kept for rows
    that carry the type there.
    """
    if v.get("type") == "outcome_resolution":
        return True
    if (v.get("subject") or {}).get("type") == "outcome_resolution":
        return True
    return v.get("verdict_type") == "outcome_resolution"


def _outcome_in_effect_id(v: dict) -> str | None:
    """The id of the outcome child core read ``v``'s outcome from, or None
    when it has none (``derived.outcome_in_effect_id``, core 4.2.0 and
    later, opensrm-5lo1)."""
    derived = v.get("derived")
    if not isinstance(derived, dict):
        return None
    child_id = derived.get("outcome_in_effect_id")
    return child_id if isinstance(child_id, str) and child_id else None


def _lacks_derived(chain: list[dict]) -> bool:
    """True when no verdict in ``chain`` carries a ``derived`` mapping.
    Core 4.2.0 and later add one to every verdict it reads (opensrm-5lo1);
    an older core returns rows as stored, with none."""
    return not any(isinstance(v.get("derived"), dict) for v in chain)


def _verdict_to_entry(v: dict) -> TimelineEntry:
    judgment = v.get("judgment") or {}
    producer = v.get("producer") or {}
    return TimelineEntry(
        verdict_id=v.get("id", ""),
        timestamp=v.get("created_at", ""),
        actor=producer.get("system", "unknown"),
        role=_role(v),
        summary=_verdict_summary(v),
        confidence=judgment.get("confidence"),
        simulator=_simulator(v),
    )


def _simulator(v: dict) -> str | None:
    """The simulator that made decision ``v``, an approval or an override
    [opensrm-7hdo]. ``producer`` does not say: it is the system that wrote it."""
    override = safe_dict(safe_dict(v.get("outcome")).get("override"))
    decided_by = {APPROVAL: custom_of(v).get("reviewer"), "outcome_resolution": override.get("by")}
    reviewer = decided_by.get(_role(v))
    return reviewer if is_simulator(reviewer) else None


def _build_accuracy(chain: list[dict]) -> list[VerdictAccuracy]:
    """For each decision in the chain, its outcome as core reads it. Outcome
    children and operator notes decide nothing, so they are skipped.

    Core returns every verdict with its outcome in effect, read from its
    outcome children, and names the child in ``derived.outcome_in_effect_id``
    [opensrm-5lo1, opensrm-i0jq]: ``outcome_status`` is that outcome's
    status, and the ``override_*`` fields come from its ``override``, which
    an operator override's child carries. Bench never looks for the child
    itself.

    A verdict with no outcome child but a stored ``outcome.status`` of
    ``overridden`` with ``override.by`` set was overridden in place by a core
    before opensrm-9pz6 (jmy.19): it reads as ``overridden``. An empty
    override dict is a malformed payload, not an override.
    """
    accuracy: list[VerdictAccuracy] = []
    for v in chain:
        if _is_outcome_resolution(v) or is_operator_note(v):
            continue
        original_id = v.get("id", "")
        if not original_id:
            continue

        # The `or {}` falls absent/None outcome and override blobs through
        # to an empty dict so the `.get()` calls return None natively.
        outcome = v.get("outcome") or {}
        status = outcome.get("status")
        override = outcome.get("override") or {}
        override_by = override.get("by")
        override_at = override.get("at")
        override_action = override.get("action")
        override_reasoning = override.get("reasoning")
        override_original_action = override.get("original_action")

        outcome_status = None
        if _outcome_in_effect_id(v) is not None:
            outcome_status = status
        elif status == "overridden" and override_by:
            # A pre-9pz6 in-place override. Stricter than core's
            # derived.reversed, which needs no override.by: jmy.19 surfaces
            # an override only with its attribution, never an empty one.
            outcome_status = "overridden"

        judgment = v.get("judgment") or {}
        accuracy.append(
            VerdictAccuracy(
                verdict_id=original_id,
                role=_role(v),
                confidence=judgment.get("confidence"),
                outcome_status=outcome_status,
                override_by=override_by,
                override_at=override_at,
                override_action=override_action,
                override_reasoning=override_reasoning,
                override_original_action=override_original_action,
            )
        )
    return accuracy


def _classify(
    accuracy: list[VerdictAccuracy], chain: list[dict]
) -> tuple[list[str], list[str]]:
    """Convert per-verdict accuracy into worked/to_improve bullets.

    Heuristic: confirmed outcome → worked; overridden → to_improve;
    other statuses (partial, superseded, expired, None) skipped — surface
    only clear signals so the bullets stay short and operator-actionable.
    Summary text comes from :func:`_verdict_summary` so timeline and
    classification never diverge on the fallback rule.
    """
    worked: list[str] = []
    to_improve: list[str] = []
    chain_by_id = {v.get("id", ""): v for v in chain}
    for record in accuracy:
        v = chain_by_id.get(record.verdict_id)
        if v is None:
            continue
        line = f"{record.role}: {_verdict_summary(v)}".strip(": ").strip()
        if not line:
            # Skip degenerate verdicts (empty role + empty summary) so
            # we don't render bare "- " bullets to the operator.
            continue
        if record.outcome_status == "confirmed":
            worked.append(line)
        elif record.outcome_status == "overridden":
            to_improve.append(line)
    return worked, to_improve


def _sort_asc_key(v: dict) -> tuple[str, str]:
    # Ascending sort key: earliest first, ties broken by verdict_id.
    return (v.get("created_at", ""), v.get("id", ""))


def _compute_duration_minutes(case: dict, chain: list[dict]) -> int | None:
    if not chain:
        return None
    case_created = case.get("created_at")
    last_event = max((v.get("created_at", "") for v in chain), default="")
    if not case_created or not last_event:
        return None
    try:
        start = datetime.fromisoformat(case_created.replace("Z", "+00:00"))
        end = datetime.fromisoformat(last_event.replace("Z", "+00:00"))
        delta = end - start
    except (ValueError, AttributeError, TypeError):
        # ValueError: malformed ISO 8601 string.
        # AttributeError: non-string created_at (e.g. None survives upstream
        # guard).
        # TypeError: mixed naive/aware datetimes during subtraction —
        # arises from migrated/legacy payloads where one side has a tz
        # offset and the other doesn't. Failing closed (return None)
        # surfaces "duration unknown" rather than crashing the panel.
        return None
    return max(0, int(delta.total_seconds() // 60))


def _derive_state(case: dict) -> ReviewState:
    return "resolved" if case.get("state") == "resolved" else "in_progress"


def _derive_severity(chain: list[dict]) -> int | None:
    # Severity comes from the latest triage verdict's metadata.custom —
    # latest wins on re-triage so the operator sees the current authoritative
    # severity, not the original (potentially superseded) call. Defensive
    # int check: a string-typed severity from a deserialisation slip would
    # otherwise reach the renderer's `f"P{n}"` format and produce garbled
    # output ("PSEV-2"). Mirror brief.py's policy: never fabricate a
    # severity, never trust a non-int.
    triage_verdicts = [
        v for v in chain
        if (v.get("subject") or {}).get("type") == "triage"
    ]
    if not triage_verdicts:
        return None
    latest = max(triage_verdicts, key=_sort_asc_key)
    custom = (latest.get("metadata") or {}).get("custom") or {}
    severity = custom.get("severity")
    return severity if isinstance(severity, int) else None


# ------------------------------------------------------------------ #
# Public API                                                           #
# ------------------------------------------------------------------ #

async def build_post_incident_review(
    client: CoreAPIClient,
    case_id: str,
) -> PostIncidentReview:
    """Build a structured review for the case.

    Returns a partial review (state="in_progress") for cases that are
    still open — operators can peek at the timeline as it builds. Fully
    resolved cases get state="resolved" and a complete review.
    """
    case = await _get_case(client, case_id)
    anchor_id = case["underlying_verdict"]
    service = case.get("service") or "unknown"

    anchor = await _get_anchor(client, anchor_id)
    descendants = await _get_descendants(client, anchor_id)

    chain = sorted([anchor, *descendants], key=_sort_asc_key)

    timeline = [_verdict_to_entry(v) for v in chain]
    accuracy = _build_accuracy(chain)
    worked, to_improve = _classify(accuracy, chain)

    return PostIncidentReview(
        case_id=case_id,
        service=service,
        severity=_derive_severity(chain),
        state=_derive_state(case),
        duration_minutes=_compute_duration_minutes(case, chain),
        timeline=timeline,
        worked=worked,
        to_improve=to_improve,
        accuracy=accuracy,
        core_lacks_derived=_lacks_derived(chain),
    )


# ------------------------------------------------------------------ #
# Renderer                                                             #
# ------------------------------------------------------------------ #

def render_post_incident_review(review: PostIncidentReview) -> str:
    """Render the review as a markdown-shaped string.

    Paste-into-retrospective-template usage. Stable output shape so
    operators can rely on section headers when piping to other tools.
    """
    lines: list[str] = []

    severity = "P?" if review.severity is None else f"P{review.severity}"
    lines.append(f"# Post-incident review: {review.case_id}")
    lines.append("")
    lines.append(f"- Service: {review.service}")
    lines.append(f"- Severity: {severity}")
    lines.append(f"- State: {review.state}")
    if review.duration_minutes is not None:
        lines.append(f"- Duration: {review.duration_minutes} minutes")

    if review.state == "in_progress":
        lines.append("")
        lines.append("DRAFT — case is still in progress; review will firm up at resolution.")

    if review.core_lacks_derived:
        lines.append("")
        lines.append(CORE_LACKS_DERIVED_NOTE)

    lines.append("")
    lines.append("## Timeline")
    if review.timeline:
        for entry in review.timeline:
            confidence = (
                f" (confidence: {entry.confidence:.2f})"
                if entry.confidence is not None
                else ""
            )
            by = f", {reviewer_label(entry.simulator)}" if entry.simulator else ""
            lines.append(
                f"- `{entry.timestamp}` — **{entry.role}** ({entry.actor}{by}): "
                f"{entry.summary}{confidence}"
            )
    else:
        lines.append("- (no events yet)")

    lines.append("")
    lines.append("## What worked")
    if review.worked:
        for line in review.worked:
            lines.append(f"- {line}")
    else:
        lines.append("- (no confirmed outcomes yet)")

    lines.append("")
    lines.append("## What to improve")
    if review.to_improve:
        for line in review.to_improve:
            lines.append(f"- {line}")
    else:
        lines.append("- (no overridden outcomes yet)")

    lines.append("")
    lines.append("## Verdict accuracy")
    if review.accuracy:
        for record in review.accuracy:
            confidence = (
                f"{record.confidence:.2f}" if record.confidence is not None else "—"
            )
            outcome = record.outcome_status or "pending"
            lines.append(
                f"- `{record.verdict_id}` ({record.role}): "
                f"confidence={confidence}, outcome={outcome}"
            )
    else:
        lines.append("- (no verdicts to score)")

    # Overrides section — rendered only when at least one VerdictAccuracy
    # carries override attribution (jmy.19, opensrm-i0jq). Omit the header
    # entirely when no overrides exist so operators reading the plain-text
    # output don't see a dangling empty section.
    override_records = [a for a in review.accuracy if a.override_by]
    if override_records:
        lines.append("")
        lines.append("## Overrides")
        for record in override_records:
            at_part = f" at {record.override_at}" if record.override_at else ""
            reason_part = (
                f" — {record.override_reasoning}" if record.override_reasoning else ""
            )
            action_part = (
                f"; was {record.override_original_action} → {record.override_action}"
                if record.override_original_action and record.override_action
                else ""
            )
            lines.append(
                f"- {record.role} (`{record.verdict_id}`): "
                f"overridden by {reviewer_label(record.override_by)}{at_part}{reason_part}{action_part}"
            )

    # A line break in a verdict's text must not forge a line of the review.
    return "\n".join(one_line(line) for line in lines)
