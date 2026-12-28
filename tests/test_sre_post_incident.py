"""Tests for ``nthlayer_bench.sre.post_incident``.

Logic-module tests use ``AsyncMock`` for ``CoreAPIClient`` and inject
``APIResult`` payloads. The post-incident review operates on JSON dicts
(HTTP response shape) — bench is HTTP-only.
"""
from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from nthlayer_common.api_client import APIResult, CoreAPIClient

from core_read import core_read, outcome_child, read_all
from threshold_fixtures import breach_verdict
from track_record_fixtures import approval, proposal, rejection
from nthlayer_common.verdicts.models import VALID_VERDICT_TYPES, Override
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_bench.sre.post_incident import (
    CORE_LACKS_DERIVED_NOTE,
    AnchorVerdictMissingError,
    CaseNotFoundError,
    CoreUnreachableError,
    PostIncidentReview,
    VerdictAccuracy,
    _build_accuracy,
    _role,
    _verdict_to_entry,
    build_post_incident_review,
    render_post_incident_review,
)
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.sre.remediation_approve import ApproveTarget, build_approval_verdict


# ------------------------------------------------------------------ #
# Fixture builders                                                     #
# ------------------------------------------------------------------ #

# _verdict default: take the wire type from subject_type.
_FROM_SUBJECT = object()


def _verdict(
    *,
    verdict_id: str,
    subject_type: str,
    created_at: str,
    reasoning: str = "",
    confidence: float | None = 0.85,
    custom: dict | None = None,
    summary: str = "",
    producer: str = "nthlayer-respond",
    parent_ids: list[str] | None = None,
    outcome_status: str | None = None,
    wire_type: str | None | object = _FROM_SUBJECT,
) -> dict:
    """A decision as core stores it: common's ``to_dict`` writes the verdict
    type as the top-level ``type``, and core's put_verdict requires one. By
    default it is ``subject_type`` when that is one of common's
    VALID_VERDICT_TYPES; ``wire_type=None`` leaves it out."""
    if wire_type is _FROM_SUBJECT:
        wire_type = subject_type if subject_type in VALID_VERDICT_TYPES else None
    v = {
        "id": verdict_id,
        "created_at": created_at,
        "subject": {"type": subject_type, "ref": "INC-TEST", "summary": summary},
        "judgment": {
            "action": "flag",
            "confidence": confidence,
            "reasoning": reasoning,
        },
        "producer": {"system": producer, "instance": "test"},
        # respond's triage keeps its answer under "result".
        "metadata": {"custom": {"result": custom} if subject_type == "triage" else custom or {}},
    }
    if wire_type is not None:
        v["type"] = wire_type
    if parent_ids is not None:
        v["parent_ids"] = parent_ids
    if outcome_status is not None:
        v["outcome_status"] = outcome_status
    return v


def _anchor() -> dict:
    return _verdict(
        verdict_id="vrd-anchor-001",
        subject_type="quality_breach",
        created_at="2026-04-28T09:55:00Z",
        reasoning="Reversal rate breach",
        producer="nthlayer-measure",
    )


def _case(
    case_id: str = "case-INC-TEST",
    service: str = "fraud-detect",
    state: str = "resolved",
    created_at: str = "2026-04-28T09:55:00Z",
) -> dict:
    return {
        "id": case_id,
        "service": service,
        "underlying_verdict": "vrd-anchor-001",
        "state": state,
        "priority": "P1",
        "created_at": created_at,
    }


def _make_client(
    *,
    case: dict | None = None,
    case_status: int = 200,
    anchor: dict | None = None,
    anchor_status: int = 200,
    descendants: list[dict] | None = None,
    descendants_status: int = 200,
    derived_read: bool = True,
) -> AsyncMock:
    """Core answering for ``case``, ``anchor`` and ``descendants``, each
    verdict read as core reads it (``core_read``) over those rows. With
    ``derived_read=False``, as a core before 4.2.0 answered: every row as
    stored, with no ``derived`` block (nthlayer-core before opensrm-5lo1,
    whose store.py and server.py have no ``derived`` at all)."""
    rows = [v for v in [anchor, *(descendants or [])] if isinstance(v, dict)]
    if derived_read and isinstance(anchor, dict):
        anchor = core_read(anchor, rows)
    if derived_read and descendants is not None:
        descendants = [core_read(v, rows) if isinstance(v, dict) else v for v in descendants]
    client = AsyncMock(spec=CoreAPIClient)
    client.get_case.return_value = APIResult(
        ok=(case_status == 200),
        status_code=case_status,
        data=case,
        error=None if case_status == 200 else f"http_{case_status}",
    )
    client.get_verdict.return_value = APIResult(
        ok=(anchor_status == 200),
        status_code=anchor_status,
        data=anchor,
        error=None if anchor_status == 200 else f"http_{anchor_status}",
    )
    client.get_descendants.return_value = APIResult(
        ok=(descendants_status == 200),
        status_code=descendants_status,
        data=descendants,
        error=None if descendants_status == 200 else f"http_{descendants_status}",
    )
    return client


# ------------------------------------------------------------------ #
# Lifecycle state                                                      #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_resolved_case_yields_state_resolved():
    client = _make_client(
        case=_case(state="resolved"),
        anchor=_anchor(),
        descendants=[],
    )
    review = await build_post_incident_review(client, "case-INC-TEST")
    assert review.state == "resolved"


@pytest.mark.asyncio
async def test_open_case_yields_state_in_progress():
    client = _make_client(
        case=_case(state="pending"),
        anchor=_anchor(),
        descendants=[],
    )
    review = await build_post_incident_review(client, "case-INC-TEST")
    assert review.state == "in_progress"


# ------------------------------------------------------------------ #
# Timeline                                                             #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_timeline_is_chronological_ascending():
    """Timeline order is opposite of brief's latest-first — chronological
    by created_at, ties broken by verdict_id."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        reasoning="SEV-2 triage",
    )
    investigation = _verdict(
        verdict_id="vrd-investigation-001",
        subject_type="investigation",
        created_at="2026-04-28T10:01:00Z",
        reasoning="bad deploy",
    )
    remediation = _verdict(
        verdict_id="vrd-remediation-001",
        subject_type="remediation",
        created_at="2026-04-28T10:02:00Z",
        custom={"proposed_action": "rollback", "target": "fraud-detect"},
    )
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=[remediation, triage, investigation],  # deliberately scrambled
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    roles_in_order = [entry.role for entry in review.timeline]
    assert roles_in_order == ["quality_breach", "triage", "investigation", "remediation"]


@pytest.mark.asyncio
async def test_timeline_entry_summary_falls_back_to_reasoning():
    """When subject.summary is empty but judgment.reasoning has content,
    the timeline entry surfaces the reasoning so operators see something."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        summary="",
        reasoning="reversal rate at 8%, target 1.5%",
    )
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage])

    review = await build_post_incident_review(client, "case-INC-TEST")

    triage_entry = next(e for e in review.timeline if e.role == "triage")
    assert triage_entry.summary == "reversal rate at 8%, target 1.5%"


# ------------------------------------------------------------------ #
# Worked / to-improve classification                                   #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_confirmed_outcome_classified_as_worked():
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        summary="SEV-2: fraud-detect reversal rate breach",
    )
    outcome = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-triage-001")
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, outcome])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert any("triage" in line and "fraud-detect" in line for line in review.worked)
    assert review.to_improve == []


@pytest.mark.asyncio
async def test_overridden_outcome_classified_as_to_improve():
    remediation = _verdict(
        verdict_id="vrd-remediation-001",
        subject_type="remediation",
        created_at="2026-04-28T10:02:00Z",
        summary="approved: rollback on fraud-detect",
        custom={"proposed_action": "rollback", "target": "fraud-detect"},
    )
    outcome = outcome_child("vrd-remediation-001", "overridden", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-remediation-001")
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=[remediation, outcome],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert any("remediation" in line for line in review.to_improve)
    assert review.worked == []


@pytest.mark.asyncio
async def test_other_outcome_statuses_not_classified():
    """Statuses other than confirmed/overridden (partial, superseded,
    expired, None) are intentionally left out of the bullets — surface
    only clear signals."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        summary="triage",
    )
    outcome = outcome_child("vrd-triage-001", "partial", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-triage-001")
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, outcome])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.worked == []
    assert review.to_improve == []


@pytest.mark.asyncio
async def test_latest_outcome_resolution_wins():
    """If a verdict has been resolved twice (resupersession), the latest
    outcome by created_at is the authoritative one."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        summary="triage",
    )
    earlier_outcome = outcome_child("vrd-triage-001", "overridden", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-triage-001-a")
    later_outcome = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T12:00:00Z", child_id="out-vrd-triage-001-b")
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=[triage, earlier_outcome, later_outcome],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    # Latest outcome (confirmed) wins → in worked, not to_improve.
    assert any("triage" in line for line in review.worked)
    assert review.to_improve == []


# ------------------------------------------------------------------ #
# Per-verdict accuracy                                                 #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_accuracy_pairs_verdict_with_outcome():
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        confidence=0.85,
    )
    outcome = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-triage-001")
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, outcome])

    review = await build_post_incident_review(client, "case-INC-TEST")

    triage_record = next(r for r in review.accuracy if r.verdict_id == "vrd-triage-001")
    assert triage_record.confidence == 0.85
    assert triage_record.outcome_status == "confirmed"
    assert triage_record.role == "triage"


@pytest.mark.asyncio
async def test_accuracy_unresolved_verdict_outcome_is_none():
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        confidence=0.8,
    )
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage])

    review = await build_post_incident_review(client, "case-INC-TEST")

    triage_record = next(r for r in review.accuracy if r.verdict_id == "vrd-triage-001")
    assert triage_record.outcome_status is None


@pytest.mark.asyncio
async def test_accuracy_excludes_outcome_resolution_verdicts():
    """Outcome resolution verdicts themselves don't get an accuracy row
    — they're meta-verdicts that resolve other verdicts, not subjects of
    accuracy in their own right."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
    )
    outcome = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:00:00Z", child_id="out-vrd-triage-001")
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, outcome])

    review = await build_post_incident_review(client, "case-INC-TEST")

    accuracy_ids = {r.verdict_id for r in review.accuracy}
    assert "out-vrd-triage-001" not in accuracy_ids


# ------------------------------------------------------------------ #
# Severity, duration, edge cases                                       #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_severity_pulled_from_latest_triage():
    triage_v1 = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        custom={"severity": 3},
    )
    triage_v2 = _verdict(
        verdict_id="vrd-triage-002",
        subject_type="triage",
        created_at="2026-04-28T10:30:00Z",
        custom={"severity": 1},
    )
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=[triage_v1, triage_v2],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.severity == 1


@pytest.mark.asyncio
async def test_severity_none_when_no_triage():
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[])
    review = await build_post_incident_review(client, "case-INC-TEST")
    assert review.severity is None


@pytest.mark.asyncio
async def test_duration_minutes_computed_from_case_to_last_event():
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:35:00Z",  # 40 min after case
    )
    client = _make_client(
        case=_case(created_at="2026-04-28T09:55:00Z"),
        anchor=_anchor(),
        descendants=[triage],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.duration_minutes == 40


@pytest.mark.asyncio
async def test_duration_minutes_none_when_chain_empty():
    """An anchor exists but no descendants — chain is non-empty (anchor
    only), so duration is computable from anchor's created_at. This pins
    the behavior for the 'minimal' case."""
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[])
    review = await build_post_incident_review(client, "case-INC-TEST")
    # Chain has anchor (created at 09:55) and case is at 09:55 → 0 min.
    assert review.duration_minutes == 0


# ------------------------------------------------------------------ #
# Error handling                                                       #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_case_not_found_raises_case_not_found_error():
    client = _make_client(case=None, case_status=404)
    with pytest.raises(CaseNotFoundError):
        await build_post_incident_review(client, "case-missing")


@pytest.mark.asyncio
async def test_anchor_missing_raises_anchor_verdict_missing_error():
    client = _make_client(case=_case(), anchor=None, anchor_status=404)
    with pytest.raises(AnchorVerdictMissingError):
        await build_post_incident_review(client, "case-INC-TEST")


@pytest.mark.asyncio
async def test_connection_failed_raises_core_unreachable():
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=None,
        descendants_status=0,
    )
    with pytest.raises(CoreUnreachableError):
        await build_post_incident_review(client, "case-INC-TEST")


# ------------------------------------------------------------------ #
# R5 Pass 3: defensive edge cases                                      #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_duration_minutes_none_on_mixed_naive_and_aware_datetimes():
    """Migration-era payloads can mix tz-naive and tz-aware ISO strings;
    subtracting them raises TypeError. Fail closed to None rather than
    crashing the refresh."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:35:00+00:00",  # tz-aware
    )
    client = _make_client(
        case=_case(created_at="2026-04-28T09:55:00"),  # tz-naive
        anchor=_anchor(),
        descendants=[triage],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.duration_minutes is None  # fail-closed, not crash


@pytest.mark.asyncio
async def test_an_outcome_child_naming_nothing_resolves_nothing():
    """An outcome_resolution row that names no verdict (no ``outcome_of``,
    empty ``parent_ids``) resolves nothing in core's read, and is no
    decision either."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
    )
    orphan = {**outcome_child("vrd-gone", "confirmed", created_at="2026-04-28T11:00:00Z",
                              child_id="out-orphan"),
              "relations": [], "parent_ids": []}
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, orphan])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert {r.verdict_id for r in review.accuracy} == {"vrd-anchor-001", "vrd-triage-001"}
    triage_record = next(r for r in review.accuracy if r.verdict_id == "vrd-triage-001")
    assert triage_record.outcome_status is None


@pytest.mark.asyncio
async def test_verdict_missing_id_is_skipped_from_accuracy():
    """A descendant verdict with no `id` can't be referenced by an
    outcome's parent_ids, so accuracy can't say anything about it.
    Skip rather than emit a record with verdict_id="" which would later
    confuse renderers and exports."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
    )
    malformed = {
        "created_at": "2026-04-28T10:01:00Z",
        "type": "investigation", "subject": {"type": "investigation"},
        "judgment": {"action": "flag", "confidence": 0.5, "reasoning": "no id"},
        # no "id" key
    }
    client = _make_client(
        case=_case(),
        anchor=_anchor(),
        descendants=[triage, malformed],
    )

    review = await build_post_incident_review(client, "case-INC-TEST")

    accuracy_ids = {r.verdict_id for r in review.accuracy}
    assert "" not in accuracy_ids


@pytest.mark.asyncio
async def test_severity_non_int_falls_back_to_none():
    """A string-typed severity from a deserialisation slip would otherwise
    reach the renderer's `f"P{n}"` format and produce garbled output
    ("PSEV-2"). Mirror brief.py's policy: never trust a non-int."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        custom={"severity": "SEV-2"},  # string, not int
    )
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.severity is None


@pytest.mark.asyncio
async def test_a_row_typed_outcome_resolution_anywhere_is_not_a_decision():
    """The type is read from the top-level ``type`` (core's to_dict child),
    ``subject.type`` or ``verdict_type``; a row typed on any of them gets no
    accuracy row."""
    triage = _verdict(
        verdict_id="vrd-triage-001",
        subject_type="triage",
        created_at="2026-04-28T10:00:00Z",
        summary="triage",
    )
    # by_verdict_type and by_subject are not rows core writes (its children
    # carry the top-level type, subject.type custom): defensive shapes for the
    # two older places _is_outcome_resolution still looks.
    by_verdict_type = {
        "id": "out-via-verdict-type",
        "created_at": "2026-04-28T11:00:00Z",
        "subject": {"type": "custom"},
        "judgment": {"action": "approve", "confidence": 1.0, "reasoning": "r"},
        "metadata": {"custom": {}},
        "verdict_type": "outcome_resolution",
    }
    by_subject = _verdict(verdict_id="out-via-subject", subject_type="outcome_resolution",
                          created_at="2026-04-28T11:01:00Z", wire_type=None)
    by_type = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:02:00Z")
    client = _make_client(case=_case(), anchor=_anchor(),
                          descendants=[triage, by_verdict_type, by_subject, by_type])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert {r.verdict_id for r in review.accuracy} == {"vrd-anchor-001", "vrd-triage-001"}


@pytest.mark.parametrize("subject_type", ["custom", "evaluation"])
@pytest.mark.asyncio
async def test_an_operator_note_is_never_scored(subject_type):
    """A note decides nothing, so it has no outcome to wait for. Bench writes
    ``custom``; ``evaluation`` shows that the subject type does not matter, as
    it does not to the notes panel (is_operator_note)."""
    note = to_dict(build_operator_note_verdict(_case(), "looks like the deploy"))
    note["subject"]["type"] = subject_type
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[note])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert {r.verdict_id for r in review.accuracy} == {"vrd-anchor-001"}


@pytest.mark.asyncio
async def test_an_operator_note_is_named_in_the_timeline():
    """A note's subject.type is ``custom``: its own type says what it is."""
    note = to_dict(build_operator_note_verdict(_case(), "looks like the deploy"))
    note["id"] = "vrd-note-001"
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[note])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert [e.role for e in review.timeline if e.verdict_id == "vrd-note-001"] == ["operator_note"]


@pytest.mark.asyncio
async def test_an_approval_is_named_wherever_the_review_lists_it():
    """An approval's subject.type is ``custom`` too. It is a decision, so
    unlike a note it keeps its accuracy row."""
    target = ApproveTarget("case-INC-TEST", "vrd-anchor-001", "rollback", "payment-api", "svc")
    approval = build_approval_verdict(target, "go", now=datetime(2026, 4, 28, 12, tzinfo=UTC))
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[approval])

    review = await build_post_incident_review(client, "case-INC-TEST")

    listed = [*review.timeline, *review.accuracy]
    assert [r.role for r in listed if r.verdict_id == approval["id"]] == ["approval"] * 2


@pytest.mark.asyncio
async def test_a_breach_is_named_by_its_type_not_by_what_it_judged():
    """measure's breach (threshold_fixtures) has subject.type ``evaluation``."""
    breach = breach_verdict("audit_backlog_lower_bound", verdict_id="vrd-anchor-001")
    client = _make_client(case=_case(), anchor=breach, descendants=[])

    review = await build_post_incident_review(client, "case-INC-TEST")

    listed = [*review.timeline, *review.accuracy]
    assert [r.role for r in listed] == ["quality_breach"] * 2


@pytest.mark.parametrize("row, role", [
    # core requires only an id, a type and a created_at (post_verdict)
    ({"type": "quality_breach"}, "quality_breach"),
    ({"type": "quality_breach", "subject": None}, "quality_breach"),
    # a blank type: core checked only that one was sent until opensrm-h45f
    ({"type": "", "subject": {"type": "triage"}}, "triage"),
    # defensive: no core has stored a row without a type
    ({}, ""),
    ({"subject": None}, ""),
])
def test_a_role_is_read_from_a_sparse_row(row, role):
    assert _role(row) == role


@pytest.mark.asyncio
async def test_a_legacy_outcome_child_reaches_its_decision():
    """The child a core before opensrm-5lo1 stored (server.py
    post_verdict_outcome at 2099055^): top-level type and outcome_status, no
    outcome dict, the original named in parent_ids only. Core's read still
    puts its status in effect."""
    triage = _verdict(verdict_id="vrd-triage-001", subject_type="triage",
                      created_at="2026-04-28T10:00:00Z", summary="triage")
    legacy = {
        "id": "out-vrd-triage-001",
        "type": "outcome_resolution",
        "service": None,
        "created_at": "2026-04-28T11:00:00Z",
        "parent_ids": ["vrd-triage-001"],
        "chain_depth": 1,
        "pipeline_latency_ms": None,
        "outcome_status": "confirmed",
        "resolution": None,
        "reasoning": None,
    }
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, legacy])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert {r.verdict_id: r.outcome_status for r in review.accuracy} == {
        "vrd-anchor-001": None, "vrd-triage-001": "confirmed"}


# Not what core writes (its outcome_in_effect_id is a str or None): bench
# reads such a derived block as naming no child, and falls back to the
# stored in-place rule.
@pytest.mark.parametrize("derived", [None, "x", {"outcome_in_effect_id": 7},
                                     {"outcome_in_effect_id": ""}])
def test_an_unusable_derived_block_names_no_child(derived):
    pending = {"id": "vrd-1", "type": "triage", "subject": {"type": "triage"},
               "outcome": {"status": "confirmed"}, "derived": derived}
    overridden = {"id": "vrd-2", "type": "triage", "subject": {"type": "triage"}, "derived": derived,
                  "outcome": {"status": "overridden", "override": {"by": "op"}}}

    accuracy = _build_accuracy([pending, overridden])

    assert [(r.verdict_id, r.outcome_status) for r in accuracy] == [
        ("vrd-1", None), ("vrd-2", "overridden")]


@pytest.mark.asyncio
async def test_a_core_before_4_2_0_resolves_nothing():
    """A core before 4.2.0 returned rows as stored, with no ``derived``
    block: bench reads no outcome from a child it would have to find."""
    triage = _verdict(verdict_id="vrd-triage-001", subject_type="triage",
                      created_at="2026-04-28T10:00:00Z")
    child = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:00:00Z")

    accuracy = _build_accuracy([triage, child])

    assert [(r.verdict_id, r.outcome_status) for r in accuracy] == [("vrd-triage-001", None)]


@pytest.mark.asyncio
@pytest.mark.parametrize(("derived_read", "lacks"), [(True, False), (False, True)])
async def test_review_flags_a_core_without_derived_reads(derived_read, lacks):
    """opensrm-j5fy: against a core before 4.2.0 every decision reads
    unresolved; the review says why instead of looking like an incident
    with no outcomes yet."""
    triage = _verdict(verdict_id="vrd-triage-001", subject_type="triage",
                      created_at="2026-04-28T10:00:00Z")
    child = outcome_child("vrd-triage-001", "confirmed", created_at="2026-04-28T11:00:00Z")
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[triage, child],
                          derived_read=derived_read)

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert review.core_lacks_derived is lacks
    triage_status = {r.verdict_id: r.outcome_status for r in review.accuracy}["vrd-triage-001"]
    assert triage_status == (None if lacks else "confirmed")


# ------------------------------------------------------------------ #
# Renderer                                                             #
# ------------------------------------------------------------------ #

class TestRenderPostIncidentReview:
    def _make_review(self, **kwargs) -> PostIncidentReview:
        defaults = dict(
            case_id="case-INC-TEST",
            service="fraud-detect",
            severity=2,
            state="resolved",
            duration_minutes=40,
        )
        defaults.update(kwargs)
        return PostIncidentReview(**defaults)

    def test_header_contains_case_service_severity(self):
        text = render_post_incident_review(self._make_review())
        assert "Post-incident review: case-INC-TEST" in text
        assert "Service: fraud-detect" in text
        assert "Severity: P2" in text
        assert "State: resolved" in text
        assert "Duration: 40 minutes" in text

    def test_severity_unknown_renders_p_question(self):
        text = render_post_incident_review(self._make_review(severity=None))
        assert "Severity: P?" in text

    def test_in_progress_state_emits_draft_banner(self):
        text = render_post_incident_review(self._make_review(state="in_progress"))
        assert "DRAFT" in text
        assert "still in progress" in text

    @pytest.mark.parametrize("lacks", [True, False])
    def test_core_lacks_derived_note(self, lacks):
        text = render_post_incident_review(self._make_review(core_lacks_derived=lacks))
        assert (CORE_LACKS_DERIVED_NOTE in text) is lacks

    def test_resolved_state_no_draft_banner(self):
        text = render_post_incident_review(self._make_review(state="resolved"))
        assert "DRAFT" not in text

    def test_empty_timeline_renders_placeholder(self):
        text = render_post_incident_review(self._make_review(timeline=[]))
        assert "(no events yet)" in text

    def test_section_headers_present(self):
        text = render_post_incident_review(self._make_review())
        assert "## Timeline" in text
        assert "## What worked" in text
        assert "## What to improve" in text
        assert "## Verdict accuracy" in text

    def test_empty_worked_renders_placeholder(self):
        text = render_post_incident_review(self._make_review())
        assert "(no confirmed outcomes yet)" in text

    def test_empty_to_improve_renders_placeholder(self):
        text = render_post_incident_review(self._make_review())
        assert "(no overridden outcomes yet)" in text


# ------------------------------------------------------------------ #
# opensrm-jmy.19: mutation-style override attribution                  #
# ------------------------------------------------------------------ #

class TestMutationStyleOverride:
    """opensrm-jmy.19, opensrm-i0jq: bench surfaces the override attribution
    of the outcome core reads in effect: an override child's, or a pre-9pz6
    in-place override stored on the original."""

    def test_build_accuracy_extracts_override_fields_from_original(self):
        """A verdict whose own outcome.status=='overridden' with a populated
        outcome.override produces a VerdictAccuracy with override_* fields."""
        chain = [
            {
                "id": "vrd-1",
                "type": "triage", "subject": {"type": "triage"},
                "judgment": {"confidence": 0.85},
                "outcome": {
                    "status": "overridden",
                    "override": {
                        "by": "operator-hash",
                        "at": "2026-05-25T10:00:00+00:00",
                        "action": "approve",
                        "reasoning": "false positive on synthetic txn",
                        "original_action": "reject",
                    },
                },
            },
        ]
        accuracy = _build_accuracy(read_all(chain))
        assert len(accuracy) == 1
        a = accuracy[0]
        assert a.verdict_id == "vrd-1"
        assert a.outcome_status == "overridden"
        assert a.override_by == "operator-hash"
        assert a.override_at == "2026-05-25T10:00:00+00:00"
        assert a.override_action == "approve"
        assert a.override_reasoning == "false positive on synthetic txn"
        assert a.override_original_action == "reject"

    def test_build_accuracy_no_override_leaves_fields_none(self):
        chain = [
            {
                "id": "vrd-1",
                "type": "triage", "subject": {"type": "triage"},
                "judgment": {"confidence": 0.85},
                "outcome": {"status": "pending"},
            },
        ]
        a = _build_accuracy(read_all(chain))[0]
        assert a.outcome_status is None  # pending isn't a final status in this view
        assert a.override_by is None
        assert a.override_reasoning is None

    def test_build_accuracy_empty_override_dict_ignored(self):
        """An empty outcome.override (malformed payload) doesn't fabricate attribution."""
        chain = [
            {
                "id": "vrd-1",
                "type": "triage", "subject": {"type": "triage"},
                "judgment": {"confidence": 0.85},
                "outcome": {"status": "overridden", "override": {}},  # empty
            },
        ]
        a = _build_accuracy(read_all(chain))[0]
        assert a.override_by is None
        assert a.outcome_status is None  # no real override → no mutation-style status

    def test_an_outcome_childs_status_reaches_its_decision(self):
        chain = [
            {"id": "vrd-1", "type": "triage", "subject": {"type": "triage"}, "judgment": {"confidence": 0.8},
             "outcome": {"status": "pending"}, "created_at": "2026-05-25T09:00:00+00:00"},
            outcome_child("vrd-1", "confirmed", created_at="2026-05-25T11:00:00+00:00"),
        ]
        accuracy_records = _build_accuracy(read_all(chain))
        assert [r.verdict_id for r in accuracy_records] == ["vrd-1"]
        assert accuracy_records[0].outcome_status == "confirmed"
        assert accuracy_records[0].override_by is None

    def test_an_override_child_carries_its_attribution(self):
        """POST /verdicts/{id}/override stores override-<id> carrying the
        Override; core's read puts it in effect on the original."""
        override = Override(
            by="operator-hash", at=datetime(2026, 5, 25, 10, 0, tzinfo=UTC),
            action="approve", reasoning="false positive", original_action="reject",
        )
        chain = [
            {"id": "vrd-1", "type": "triage", "subject": {"type": "triage"}, "judgment": {"confidence": 0.85},
             "created_at": "2026-05-25T09:00:00+00:00"},
            outcome_child("vrd-1", "overridden", created_at="2026-05-25T10:00:00+00:00",
                          override=override),
        ]
        a = _build_accuracy(read_all(chain))[0]
        assert a.outcome_status == "overridden"
        assert a.override_by == "operator-hash"
        assert a.override_at == "2026-05-25T10:00:00+00:00"
        assert a.override_action == "approve"
        assert a.override_reasoning == "false positive"
        assert a.override_original_action == "reject"

    def test_render_includes_override_section(self):
        """When a verdict has mutation-style override attribution, the
        rendered post-incident output includes an 'Overrides' section."""
        review = PostIncidentReview(
            case_id="case-1",
            service="fraud-detect",
            severity=2,
            state="resolved",
            duration_minutes=15,
            accuracy=[
                VerdictAccuracy(
                    verdict_id="vrd-1",
                    role="triage",
                    confidence=0.85,
                    outcome_status="overridden",
                    override_by="operator-hash",
                    override_at="2026-05-25T10:00:00+00:00",
                    override_action="approve",
                    override_reasoning="false positive",
                    override_original_action="reject",
                ),
            ],
        )
        output = render_post_incident_review(review)
        assert "## Overrides" in output  # section header rendered
        assert "operator-hash" in output  # operator attribution surfaced
        assert "false positive" in output  # reasoning surfaced
        assert "reject → approve" in output  # action transition surfaced

    def test_render_omits_override_section_when_no_overrides(self):
        """No mutation-style override → no 'Overrides' header in the output."""
        review = PostIncidentReview(
            case_id="case-2",
            service="fraud-detect",
            severity=2,
            state="resolved",
            duration_minutes=15,
            accuracy=[
                VerdictAccuracy(
                    verdict_id="vrd-1",
                    role="triage",
                    confidence=0.85,
                    outcome_status="confirmed",
                ),
            ],
        )
        output = render_post_incident_review(review)
        assert "Overrides" not in output  # no section when no overrides exist

    def test_a_later_outcome_child_is_in_effect_over_an_in_place_override(self):
        """Core reads the latest outcome child in effect (A1 §4.6 C3), so a
        confirmation after a pre-9pz6 in-place override replaces it, override
        included."""
        chain = [
            {
                "id": "vrd-1",
                "type": "triage", "subject": {"type": "triage"},
                "judgment": {"confidence": 0.85},
                "created_at": "2026-05-25T09:00:00+00:00",
                "outcome": {
                    "status": "overridden",
                    "override": {
                        "by": "operator-hash",
                        "at": "2026-05-25T10:00:00+00:00",
                        "action": "approve",
                        "reasoning": "false positive",
                        "original_action": "reject",
                    },
                },
            },
            outcome_child("vrd-1", "confirmed", created_at="2026-05-25T11:00:00+00:00"),
        ]
        a = [r for r in _build_accuracy(read_all(chain)) if r.verdict_id == "vrd-1"][0]
        assert a.outcome_status == "confirmed"
        assert a.override_by is None

    def test_render_multiple_overrides_preserves_accuracy_order(self):
        """Multiple verdicts with overrides render in review.accuracy order."""
        review = PostIncidentReview(
            case_id="case-3",
            service="fraud-detect",
            severity=2,
            state="resolved",
            duration_minutes=15,
            accuracy=[
                VerdictAccuracy(
                    verdict_id="vrd-A", role="triage", confidence=0.85,
                    outcome_status="overridden",
                    override_by="alice", override_at="2026-05-25T10:00:00+00:00",
                    override_action="approve",
                ),
                VerdictAccuracy(
                    verdict_id="vrd-B", role="remediation", confidence=0.91,
                    outcome_status="overridden",
                    override_by="bob", override_at="2026-05-25T10:05:00+00:00",
                    override_action="rollback",
                ),
            ],
        )
        output = render_post_incident_review(review)
        # alice line precedes bob line — order matches accuracy order.
        assert output.index("alice") < output.index("bob")

    def test_render_empty_role_with_override_does_not_crash(self):
        """A verdict with empty role but populated override renders without raising."""
        review = PostIncidentReview(
            case_id="case-4",
            service="fraud-detect",
            severity=2,
            state="resolved",
            duration_minutes=15,
            accuracy=[
                VerdictAccuracy(
                    verdict_id="vrd-empty-role",
                    role="",  # degenerate
                    confidence=0.85,
                    outcome_status="overridden",
                    override_by="operator-hash",
                    override_at="2026-05-25T10:00:00+00:00",
                ),
            ],
        )
        # Must not raise.
        output = render_post_incident_review(review)
        assert "operator-hash" in output
        assert "vrd-empty-role" in output


# -- a simulator's decisions (opensrm-7hdo) -----------------------------------

@pytest.mark.parametrize(("decide", "role"), [
    (approval, "approval"), (rejection, "outcome_resolution")])
@pytest.mark.parametrize(("reviewer", "simulator"), [
    ("nthlayer-sim", "nthlayer-sim"), ("alice", None)])
async def test_the_review_marks_a_decision_a_simulator_made(decide, role, reviewer, simulator):
    rows = read_all([_anchor(), proposal("p", parents=("vrd-anchor-001",), incident="INC-TEST"), decide("p", by=reviewer)])
    client = _make_client(case=_case(), anchor=rows[0], descendants=rows[1:])

    review = await build_post_incident_review(client, "case-INC-TEST")

    assert {e.role: e.simulator for e in review.timeline if e.role in ("remediation", role)} == {
        "remediation": None, role: simulator}
    text = render_post_incident_review(review)
    named = [line for line in text.split("\n") if "nthlayer-sim" in line]
    assert all("nthlayer-sim (simulated)" in line for line in named)
    # The timeline names it, and for a reject the overrides section too.
    assert len(named) == ((1 if role == "approval" else 2) if simulator else 0)


@pytest.mark.parametrize("role", ["approval", "outcome_resolution"])
@pytest.mark.parametrize("fields", [
    {"metadata": "x", "outcome": "x"},
    {"metadata": {"custom": ["nthlayer-sim"]}, "outcome": {"override": ["nthlayer-sim"]}},
    {"metadata": {"custom": {"reviewer": ["nthlayer-sim"]}}, "outcome": {"override": {"by": 7}}},
])
def test_a_decision_with_no_readable_reviewer_names_no_simulator(role, fields):
    assert _verdict_to_entry({"id": "d", "type": role, **fields}).simulator is None


# What core accepts in a verdict's own fields [opensrm-ao2x].
@pytest.mark.parametrize("value", ["text", 7, ["a"], {"a": {"b": 1}}])
@pytest.mark.parametrize("name", ["subject", "judgment", "metadata", "producer", "parent_ids",
                                  "outcome", "derived"])
async def test_a_malformed_verdict_does_not_take_the_review_away(name, value):
    triage = _verdict(verdict_id="vrd-t", subject_type="triage", reasoning="r",
                      created_at="2026-04-28T10:00:00Z", custom={"severity": 2})
    bad = {**triage, "id": "vrd-bad", "type": "triage", name: value}
    client = _make_client(case=_case(), anchor={**_anchor(), name: value}, descendants=[triage, bad])
    review = await build_post_incident_review(client, "case-INC-TEST")
    assert {e.verdict_id for e in review.timeline} == {"vrd-anchor-001", "vrd-t", "vrd-bad"}
    assert "r" in {e.summary for e in review.timeline}
    render_post_incident_review(review)


@pytest.mark.parametrize("field", ["by", "at", "action", "reasoning", "original_action"])
async def test_an_override_field_that_is_not_text_is_left_out(field):
    override = {"by": "alice", "at": "t", "action": "reject", "reasoning": "why",
                "original_action": "flag"}
    row = _verdict(verdict_id="vrd-r", subject_type="remediation",
                   created_at="2026-04-28T10:00:00Z")
    row["outcome"] = {"status": "overridden", "override": {**override, field: ["x"]}}
    client = _make_client(case=_case(), anchor=_anchor(), descendants=[row])
    review = await build_post_incident_review(client, "case-INC-TEST")
    (record,) = [a for a in review.accuracy if a.verdict_id == "vrd-r"]
    assert getattr(record, f"override_{field}") is None
    assert "['x']" not in render_post_incident_review(review)


@pytest.mark.parametrize("outcome", [
    {"status": ["overridden"]}, {"status": "overridden", "override": ["alice"]},
    {"status": "overridden", "override": "alice"}])
async def test_an_outcome_that_cannot_be_read_is_not_an_override(outcome):
    row = _verdict(verdict_id="vrd-r", subject_type="remediation", created_at="2026-04-28T10:00:00Z")
    row.update(outcome=outcome, derived={"outcome_in_effect_id": "out-vrd-r"})
    client = _make_client(case=_case(), anchor=_anchor())
    client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=[row])
    review = await build_post_incident_review(client, "case-INC-TEST")
    (record,) = [a for a in review.accuracy if a.verdict_id == "vrd-r"]
    assert record.override_by is None
    assert record.outcome_status == (None if isinstance(outcome["status"], list) else "overridden")
