"""Paging brief — current-state snapshot for the case-detail right pane.

Walks descendants of the case's ``underlying_verdict`` (Bead 1's
trigger anchor), picks the latest verdict for each respond role
(triage, investigation, remediation), and assembles a structured
``PagingBrief`` answering: what's broken, why, what can I do?

Every field traces to a verdict — no LLM call, no hallucination.

Spec: ``docs/superpowers/specs/2026-04-28-p4-bench-brief-design.md``.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.thresholds import one_line
from nthlayer_bench.sre.verdict_fields import (
    approval_result_of,
    confidence_of,
    custom_of,
    is_degraded,
    nonempty_str,
    own_chain,
    reasoning_of,
    result_of,
    severity_of,
    subject_summary_of,
    subject_type_of,
    triggers_outside_chain,
)

BriefState = Literal[
    "minimal",                  # Anchor verdict only; no respond chain yet
    "triage_complete",          # Triage verdict present
    "investigation_complete",   # Triage + investigation present
    "remediation_proposed",     # Triage + investigation + remediation present
]

# respond's agents, in the order of its steps (investigation and communication
# are one step).
_AGENTS = ("triage", "investigation", "communication", "remediation")

# Shown when no agent will give a cause any more.
NO_CAUSE = "not known"
TAKE_OVER = "Recommended: manual intervention required"


@dataclass
class PagingBrief:
    """Structured paging brief assembled from the case's verdict chain."""

    case_id: str
    service: str
    severity: int | None
    summary: str
    likely_cause: str | None = None
    cause_confidence: float | None = None
    blast_radius: list[str] = field(default_factory=list)
    recommended_action: str | None = None
    recommended_target: str | None = None
    # What became of the action once approved, in respond's words. When set,
    # there is no recommendation: it has been acted on.
    approval_result: str | None = None
    state: BriefState = "minimal"
    # The respond agents still to answer.
    awaiting: list[str] = field(default_factory=list)
    # The respond agents that failed, in ``_AGENTS`` order.
    failed: list[str] = field(default_factory=list)
    # What opened the incident and is not in the case's own chain: correlate's
    # snapshot, when there is one (sre/case_context.py finds it), and any other
    # breach in it.
    triggers_outside_chain: frozenset[str] = frozenset()

    @property
    def handed_over(self) -> bool:
        """No proposal has come and none will: an agent failed, and respond
        then leaves the incident to a person."""
        return self.state != "remediation_proposed" and "remediation" not in self.awaiting


class BriefError(Exception):
    """Raised when the brief cannot be built."""


class CaseNotFoundError(BriefError):
    """The case_id does not exist in core."""


class AnchorVerdictMissingError(BriefError):
    """The case's underlying_verdict was not found — data integrity issue."""


class CoreUnreachableError(BriefError):
    """Core's HTTP API is unreachable (connection failed or non-2xx)."""


# State derivation table. Keys are (triage_present, investigation_present,
# remediation_present); values are (state, awaiting_list).
#
# Inconsistency case — investigation present without triage — is treated as
# "minimal" (the anchor is the summary source). This shouldn't occur in
# v1.5's respond pipeline (triage emits first); flagging the anomaly belongs
# in respond's instrumentation, not here.
_STATE_TABLE: dict[tuple[bool, bool, bool], tuple[BriefState, list[str]]] = {
    (False, False, False): ("minimal",                ["triage", "investigation", "remediation"]),
    (False, False, True):  ("minimal",                ["triage", "investigation", "remediation"]),
    (False, True,  False): ("minimal",                ["triage", "investigation", "remediation"]),
    (False, True,  True):  ("minimal",                ["triage", "investigation", "remediation"]),
    (True,  False, False): ("triage_complete",        ["investigation", "remediation"]),
    (True,  False, True):  ("triage_complete",        ["investigation", "remediation"]),
    (True,  True,  False): ("investigation_complete", ["remediation"]),
    (True,  True,  True):  ("remediation_proposed",   []),
}


def _derive_state(
    triage: dict | None,
    investigation: dict | None,
    remediation: dict | None,
) -> tuple[BriefState, list[str]]:
    key = (triage is not None, investigation is not None, remediation is not None)
    state, awaiting = _STATE_TABLE[key]
    # Return a fresh list so callers can mutate without affecting the table.
    return state, list(awaiting)


def _sort_key(verdict: dict) -> tuple[str, str]:
    # Tuple of (created_at, id). Caller sorts with reverse=True so most-recent
    # comes first; on tie, the higher verdict_id wins. Tie-breaker is
    # deterministic but arbitrary; at v1.5 demo scale simultaneous verdicts
    # are unlikely. If production usage surfaces ordering issues, switch to
    # a chain-depth tiebreaker via parent_ids.
    return (verdict.get("created_at", ""), verdict.get("id", ""))


async def build_paging_brief(
    client: CoreAPIClient,
    case_id: str,
) -> PagingBrief:
    """Build a paging brief from the current state of a case's verdict chain.

    Walks descendants of ``case["underlying_verdict"]``, leaves out those of
    another case on the same breach, selects the latest verdict per respond
    role, and projects them into a ``PagingBrief``.
    """
    case = await _get_case(client, case_id)
    anchor_id = case["underlying_verdict"]
    service = case.get("service") or "unknown"

    anchor = await _get_anchor(client, anchor_id)
    descendants = await _get_descendants(client, anchor_id)

    chain = sorted(own_chain(case_id, [anchor, *descendants]), key=_sort_key, reverse=True)

    latest_by_role: dict[str, dict] = {}
    for v in chain:
        role = subject_type_of(v)
        if role:
            latest_by_role.setdefault(role, v)

    triage = latest_by_role.get("triage")
    investigation = latest_by_role.get("investigation")
    remediation = latest_by_role.get("remediation")

    severity, blast_radius, summary = _project_triage(triage, anchor, case)
    likely_cause, cause_confidence = _project_investigation(investigation)
    recommended_action, recommended_target = _project_remediation(remediation)
    state, awaiting = _derive_state(triage, investigation, remediation)
    failed = [role for role in _AGENTS if is_degraded(latest_by_role.get(role, {}))]
    # respond escalates when an agent of a step failed, and runs no later step
    # (workers respond/coordinator.py ``_check_escalation``).
    if failed == ["communication"]:
        # The investigation is of the same step, and may still be running.
        awaiting = [role for role in awaiting if role != "remediation"]
    elif failed:
        awaiting = []

    return PagingBrief(
        case_id=case_id,
        service=service,
        severity=severity,
        summary=summary,
        likely_cause=likely_cause,
        cause_confidence=cause_confidence,
        blast_radius=blast_radius,
        recommended_action=recommended_action,
        recommended_target=recommended_target,
        approval_result=approval_result_of(remediation) if remediation else None,
        state=state,
        awaiting=awaiting,
        failed=failed,
        triggers_outside_chain=triggers_outside_chain(case_id, chain),
    )


async def _get_case(client: CoreAPIClient, case_id: str) -> dict:
    result = await client.get_case(case_id)
    if result.ok:
        return result.data
    if result.status_code == 404:
        raise CaseNotFoundError(case_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise BriefError(f"get_case failed: {result.error} (status={result.status_code})")


async def _get_anchor(client: CoreAPIClient, anchor_id: str) -> dict:
    result = await client.get_verdict(anchor_id)
    if result.ok:
        return result.data
    if result.status_code == 404:
        raise AnchorVerdictMissingError(anchor_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise BriefError(f"get_verdict failed: {result.error} (status={result.status_code})")


async def _get_descendants(client: CoreAPIClient, anchor_id: str) -> list[dict]:
    result = await client.get_descendants(anchor_id)
    if result.ok:
        return result.data or []
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise BriefError(
        f"get_descendants failed: {result.error} (status={result.status_code})"
    )


def _summary(verdict: dict) -> str:
    """The verdict's reasoning, or its subject's summary when it has none, as
    measure's breach verdicts do not (workers ``measure/verdict_shape.py``)."""
    return reasoning_of(verdict) or subject_summary_of(verdict) or ""


def _project_triage(
    triage: dict | None,
    anchor: dict,
    case: dict,
) -> tuple[int | None, list[str], str]:
    if triage is None or is_degraded(triage):
        # The anchor carries what's known; a failed triage only its own error.
        # A case with no breach verdict is anchored on that triage.
        if is_degraded(anchor):
            return None, [], nonempty_str(case.get("briefing")) or ""
        return None, [], _summary(anchor)

    blast_radius = result_of(triage).get("blast_radius")
    services = blast_radius if isinstance(blast_radius, list) else []
    return severity_of(triage), [one_line(s) for s in services], _summary(triage)


def _project_investigation(
    investigation: dict | None,
) -> tuple[str | None, float | None]:
    # A failed agent's reasoning is its own error, not why the service broke.
    if investigation is None or is_degraded(investigation):
        return None, None
    cause = reasoning_of(investigation) or nonempty_str(result_of(investigation).get("root_cause"))
    return cause, confidence_of(investigation)


def _project_remediation(
    remediation: dict | None,
) -> tuple[str | None, str | None]:
    if remediation is None:
        return None, None
    custom = custom_of(remediation)
    if approval_result_of(remediation):
        return None, None
    return nonempty_str(custom.get("proposed_action")), nonempty_str(custom.get("target"))


# Severity emoji and label tables — preserve legacy renderer parity.
_SEVERITY_EMOJI = {1: "\U0001f534", 2: "\U0001f7e0", 3: "\U0001f7e1", 4: "\U0001f535"}
_SEVERITY_LABEL = {1: "P1", 2: "P2", 3: "P3", 4: "P4"}


def status_line(brief: PagingBrief) -> str:
    """How far respond has come, or "" when its proposal says so already.

    A failed agent is named in place of the state, which counts it as done."""
    if brief.failed:
        status = f"{', '.join(brief.failed)} failed"
    elif brief.state == "remediation_proposed":
        return ""
    else:
        status = brief.state
    awaiting = f" (awaiting: {', '.join(brief.awaiting)})" if brief.awaiting else ""
    return f"Status: {status}{awaiting}"


def render_brief(brief: PagingBrief) -> str:
    """Render a ``PagingBrief`` to plain text.

    Used by tests and any future text-only consumer (CLI wrapper, log
    emission). The Textual widget shares ``status_line`` and renders the rest itself.
    """
    if brief.severity is None:
        header = f"Severity: unknown — {brief.service}"
    else:
        emoji = _SEVERITY_EMOJI.get(brief.severity, "")
        label = _SEVERITY_LABEL.get(brief.severity, f"P{brief.severity}")
        prefix = f"{emoji} {label}".strip()
        header = f"{prefix}: {brief.service}"

    lines: list[str] = [header]

    if status := status_line(brief):
        lines.append(status)

    lines.append("")
    lines.append(f"What's happening: {brief.summary}")

    if brief.likely_cause:
        if brief.cause_confidence is not None:
            lines.append(
                f"Likely cause: {brief.likely_cause} (confidence: {brief.cause_confidence:.2f})"
            )
        else:
            lines.append(f"Likely cause: {brief.likely_cause}")
    elif brief.state == "investigation_complete" or not brief.awaiting:
        lines.append(f"Likely cause: {NO_CAUSE}")
    else:
        lines.append("Likely cause: Investigation in progress")

    if brief.blast_radius:
        lines.append(f"Blast radius: {', '.join(brief.blast_radius)}")

    if brief.state == "remediation_proposed":
        if brief.approval_result:
            lines.append(f"Approval result: {brief.approval_result}")
        elif brief.recommended_action:
            if brief.recommended_target:
                lines.append(
                    f"Recommended: {brief.recommended_action} on {brief.recommended_target}"
                )
            else:
                lines.append(f"Recommended: {brief.recommended_action}")
        else:
            # Degraded remediation: a verdict was emitted but the agent had no
            # action to propose. Surface the human-takeover ask explicitly.
            lines.append(TAKE_OVER)
    elif brief.handed_over:
        lines.append(TAKE_OVER)
    # Otherwise a pre-`remediation_proposed` state shows no Recommended line — even if
    # an orphan remediation verdict made `recommended_action` non-None on a
    # system-inconsistency case, the chain is too partial to be reliable.

    lines.append("")
    lines.append(f"Case: {brief.case_id}")

    return "\n".join(lines)
