"""Tests for ``nthlayer_bench.sre.track_record`` (opensrm-c7ix)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import pytest
from core_read import outcome_child
from nthlayer_common.api_client import APIResult
from remediation_fixtures import produced
from track_record_fixtures import NOW, Core, ago, approval, ok, proposal, rejection

import nthlayer_bench.sre.track_record as tr
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.remediation_proposal import proposed_action
from nthlayer_bench.sre.stamps import UNDATED
from nthlayer_bench.sre.track_record import (
    Decision,
    ProposalRecord,
    Range,
    Tally,
    TrackRecord,
    TrackRecordError,
    by_action,
    confident_rejected,
    fetch_track_record,
    find_case_id,
    rejected_line,
    render_track_record,
    tally,
)


async def _read(*rows: dict, range_: Range = Range.DAY) -> TrackRecord:
    return await fetch_track_record(Core(*rows), range_, now=NOW)


async def _only(*rows: dict) -> ProposalRecord:
    (record,) = (await _read(*rows)).proposals
    return record


def _record(vid: str = "p", **fields) -> ProposalRecord:
    return ProposalRecord(**{
        "verdict_id": vid, "service": "payment-api", "action": "rollback", "confidence": 0.82,
        "created_at": ago(hours=1), "decision": Decision.WAITING, **fields})


# -- what became of one proposal ---------------------------------------------

async def test_an_undecided_proposal_waits():
    record = await _only(proposal("p", confidence=0.6, service="checkout"))

    assert record == ProposalRecord(
        verdict_id="p", service="checkout", action="rollback", confidence=0.6,
        created_at=ago(hours=1), decision=Decision.WAITING, reviewer=None, decided_at=None,
        incident_id="INC-2026-0001")


async def test_an_approved_proposal_names_who_approved_it_and_when():
    record = await _only(proposal("p"), approval("p", by="alice", at=ago(minutes=5)))

    assert (record.decision, record.reviewer, record.decided_at) == (
        Decision.APPROVED, "alice", ago(minutes=5))


async def test_a_rejected_proposal_names_who_rejected_it_and_when():
    record = await _only(proposal("p"), rejection("p", by="bob", at=ago(minutes=7)))

    assert (record.decision, record.reviewer, record.decided_at) == (
        Decision.REJECTED, "bob", ago(minutes=7))


async def test_a_reversal_has_the_last_word_over_an_approval():
    record = await _only(proposal("p"), approval("p", by="alice"), rejection("p", by="bob"))

    assert (record.decision, record.reviewer) == (Decision.REJECTED, "bob")


async def test_an_approved_proposal_that_ran_and_was_confirmed_stays_approved():
    confirmed = outcome_child("p", "confirmed", created_at=ago(minutes=1).isoformat())
    record = await _only(proposal("p"), approval("p"), confirmed)

    assert record.decision is Decision.APPROVED


async def test_an_outcome_with_no_approval_is_neither_waiting_nor_approved():
    expired = outcome_child("p", "expired", created_at=ago(minutes=1).isoformat())
    record = await _only(proposal("p"), expired)

    assert record.decision is Decision.SETTLED


async def test_the_first_of_two_approvals_is_the_decision():
    second = approval("p", by="bob", at=ago(minutes=5)) | {"id": "approval-second"}
    record = await _only(proposal("p"), approval("p", by="alice", at=ago(minutes=20)), second)

    assert (record.reviewer, record.decided_at) == ("alice", ago(minutes=20))


async def test_an_approval_of_another_proposal_decides_nothing():
    record = await _read(proposal("p"), proposal("q"), approval("q"))

    assert {p.verdict_id: p.decision for p in record.proposals} == {
        "p": Decision.WAITING, "q": Decision.APPROVED}


@pytest.mark.parametrize("name", ["remediation_degraded", "remediation_no_action"])
async def test_a_remediation_that_names_no_action_is_not_a_proposal(name):
    escalation = produced(name, 0) | {"created_at": ago(hours=1).isoformat()}

    assert (await _read(escalation)).proposals == ()


async def test_a_remediation_another_system_wrote_is_not_respond_s_proposal():
    other = proposal("p")
    other["producer"]["system"] = "someone-else"

    assert (await _read(other)).proposals == ()


async def test_rows_core_stored_as_sent_do_not_break_the_count():
    """Core checks only id, type and created_at (server.py post_verdict)."""
    rows = [
        proposal("text-metadata") | {"metadata": "x"},
        proposal("no-judgment") | {"judgment": None},
        proposal("no-service") | {"service": None},
        proposal("list-outcome") | {"outcome": ["x"]},
        proposal("blank-action", action=""),
        proposal("number-action", action=7),
        approval("list-outcome") | {"id": "a0", "judgment": None},
        approval("no-judgment") | {"id": "a1", "metadata": ["x"]},
        approval("no-service") | {"id": "a2", "parent_ids": "no-service"},
        approval("no-service") | {"id": "a3", "parent_ids": [["no-service"], 3]},
    ]
    records = {p.verdict_id: p for p in (await _read(*rows)).proposals}

    assert set(records) == {"no-judgment", "no-service", "list-outcome"}
    assert records["no-judgment"].confidence is None
    assert records["list-outcome"].decision is not Decision.APPROVED
    assert (records["no-judgment"].decision, records["no-judgment"].reviewer) == (
        Decision.APPROVED, None)
    assert (records["no-service"].decision, records["no-service"].service) == (
        Decision.WAITING, None)


async def test_a_proposal_with_an_unreadable_date_is_counted_as_the_oldest():
    core = Core()
    core.get_verdicts = AsyncMock(return_value=ok([proposal("p") | {"created_at": "x", "service": ""}]))
    (record,) = (await fetch_track_record(core, now=NOW)).proposals

    assert (record.created_at, record.service) == (UNDATED, None)


def test_only_a_remediation_proposes_an_action():
    verdict = proposal("p")
    assert proposed_action(verdict) == "rollback"

    verdict["type"] = verdict["subject"]["type"] = "triage"
    assert proposed_action(verdict) is None


# -- which proposals are counted ----------------------------------------------

@pytest.mark.parametrize(("range_", "counted"), [
    (Range.DAY, ["day"]),
    (Range.WEEK, ["day", "week"]),
    (Range.ALL, ["day", "week", "old"]),
])
async def test_a_range_counts_the_proposals_made_in_it(range_, counted):
    record = await _read(
        proposal("old", made=ago(days=7, seconds=1)), proposal("week", made=ago(hours=24, seconds=1)),
        proposal("day", made=ago(hours=24)), range_=range_)

    assert [p.verdict_id for p in record.proposals] == counted
    assert (record.range, record.counted_since) == (range_, None)


@pytest.mark.parametrize(("range_", "remediations", "approvals"), [
    (Range.DAY, ago(hours=24), ago(hours=24, minutes=5)),
    (Range.WEEK, ago(days=7), ago(days=7, minutes=5)),
    (Range.ALL, None, None),
])
async def test_core_is_asked_for_the_range_and_no_more(range_, remediations, approvals):
    """Approvals from five minutes earlier, for clocks that disagree."""
    core = Core()
    await fetch_track_record(core, range_, now=NOW)

    assert [(q["type"], q["after"]) for q in core.queries] == [
        (kind, after and after.isoformat())
        for kind, after in (("remediation", remediations), ("approval", approvals))]


def test_the_range_key_goes_round_the_three_ranges():
    assert [Range.DAY.next(), Range.WEEK.next(), Range.ALL.next()] == [
        Range.WEEK, Range.ALL, Range.DAY]


async def test_the_range_is_taken_back_from_the_current_time_by_default():
    core = Core()
    before = datetime.now(timezone.utc) - timedelta(hours=24)
    await fetch_track_record(core)
    after = datetime.now(timezone.utc) - timedelta(hours=24)

    assert before <= datetime.fromisoformat(core.queries[0]["after"]) <= after


# -- reading more than one page -----------------------------------------------

@pytest.fixture
def pages_of_three(monkeypatch):
    monkeypatch.setattr(tr, "PAGE", 3)


def test_a_refresh_reads_up_to_five_pages_of_the_most_core_returns():
    assert (tr.PAGE, tr.MAX_PAGES) == (1000, 5)
    assert tr.CLOCK_SKEW == timedelta(minutes=5)


async def test_every_page_is_read_and_a_shared_stamp_is_neither_lost_nor_counted_twice(pages_of_three):
    # The first page ends between two that share a stamp.
    stamps = [1, 2, 3, 3, 4, 5, 6, 7]
    rows = [proposal(f"p{i}", made=ago(minutes=m)) for i, m in enumerate(stamps)]
    record = await _read(*rows, *(approval(f"p{i}", at=ago(seconds=i)) for i in range(8)))

    assert sorted(p.verdict_id for p in record.proposals) == [f"p{i}" for i in range(8)]
    assert {p.decision for p in record.proposals} == {Decision.APPROVED}
    assert record.counted_since is None


async def test_a_last_page_that_is_exactly_full_is_not_called_cut_short(pages_of_three):
    record = await _read(*(proposal(f"p{i}", made=ago(minutes=i)) for i in range(3)))

    assert (len(record.proposals), record.counted_since) == (3, None)


async def test_more_than_a_refresh_reads_is_counted_up_to_a_stated_time(pages_of_three, monkeypatch):
    monkeypatch.setattr(tr, "MAX_PAGES", 2)
    core = Core(*(proposal(f"p{i}", made=ago(minutes=i)) for i in range(1, 9)))
    record = await fetch_track_record(core, Range.ALL, now=NOW)

    # Two pages end on p5's stamp, which others may share: it is not counted.
    assert record.counted_since == ago(minutes=5)
    assert [p.verdict_id for p in record.proposals] == ["p1", "p2", "p3", "p4"]
    assert len([q for q in core.queries if q["type"] == "remediation"]) == 2
    assert core.queries[-1]["after"] == (ago(minutes=5) - tr.CLOCK_SKEW).isoformat()


async def test_a_proposal_whose_approval_may_be_unread_is_not_counted_as_waiting(
        pages_of_three, monkeypatch):
    monkeypatch.setattr(tr, "MAX_PAGES", 1)
    record = await _read(
        proposal("old", made=ago(minutes=50)), approval("old", at=ago(minutes=40)),
        proposal("new", made=ago(minutes=5)),
        *(approval("x", at=ago(minutes=m)) | {"id": f"a{m}"} for m in (10, 20, 30)))

    assert record.counted_since == ago(minutes=30) + tr.CLOCK_SKEW
    assert [p.verdict_id for p in record.proposals] == ["new"]


async def test_when_both_lists_are_cut_the_later_cut_is_the_one_stated(pages_of_three, monkeypatch):
    monkeypatch.setattr(tr, "MAX_PAGES", 1)
    record = await _read(
        *(proposal(f"p{m}", made=ago(minutes=m)) for m in (10, 50, 90, 95)),
        *(approval("x", at=ago(minutes=m)) | {"id": f"a{m}"} for m in (20, 30, 40, 45)))

    assert record.counted_since == ago(minutes=40) + tr.CLOCK_SKEW
    assert [p.verdict_id for p in record.proposals] == ["p10"]


async def test_an_approval_a_slow_clock_dated_before_its_proposal_counts(
        pages_of_three, monkeypatch):
    monkeypatch.setattr(tr, "MAX_PAGES", 1)
    # The proposal opens the range; its approval is dated before it.
    first = await _read(proposal("p", made=ago(hours=24)), approval("p", at=ago(hours=24, minutes=4)))
    # The approvals are cut just above such an approval: not shown as waiting.
    cut = await _read(
        proposal("p", made=ago(minutes=28)), approval("p", at=ago(minutes=31)),
        *(approval("x", at=ago(minutes=m)) | {"id": f"a{m}"} for m in (10, 20, 30)))

    assert [p.decision for p in first.proposals] == [Decision.APPROVED]
    assert cut.proposals == ()


async def test_more_rows_at_one_instant_than_a_page_holds_ends_the_read(pages_of_three):
    core = Core(proposal("new", made=ago(minutes=1)),
                *(proposal(f"p{i}", made=ago(minutes=9)) for i in range(5)))
    record = await fetch_track_record(core, now=NOW)

    assert record.counted_since == ago(minutes=9)
    assert [p.verdict_id for p in record.proposals] == ["new"]
    assert len(core.queries) == 3  # two of proposals, one of approvals


async def test_a_page_whose_last_row_has_no_readable_date_is_an_error(pages_of_three):
    core = Core()
    core.get_verdicts = AsyncMock(return_value=ok([proposal("p") | {"created_at": "x"}] * 3))

    with pytest.raises(TrackRecordError):
        await fetch_track_record(core, now=NOW)


# -- failures -----------------------------------------------------------------

UNREACHABLE = APIResult(ok=False, status_code=0, error="connection_error")
FAILED = APIResult(ok=False, status_code=500, error="boom")


@pytest.mark.parametrize(("answer", "error"), [
    (UNREACHABLE, CoreUnreachableError),
    (FAILED, TrackRecordError),
    (APIResult(ok=True, status_code=200, data=None), TrackRecordError),
])
@pytest.mark.parametrize("failing", ["remediation", "approval"])
async def test_no_count_is_given_when_core_does_not_answer(failing, answer, error):
    async def get_verdicts(*, verdict_type, **_):
        return answer if verdict_type == failing else ok([])

    with pytest.raises(error):
        await fetch_track_record(AsyncMock(get_verdicts=get_verdicts), now=NOW)


# -- counting -----------------------------------------------------------------

DECIDED = [
    _record("1", action="rollback", decision=Decision.APPROVED),
    _record("2", action="rollback", decision=Decision.APPROVED),
    _record("3", action="rollback", decision=Decision.REJECTED),
    _record("4", action="scale_up", decision=Decision.WAITING),
    _record("5", action="scale_up", decision=Decision.SETTLED),
    _record("6", action="disable_canary", decision=Decision.WAITING),
    _record("7", action="disable_canary", decision=Decision.REJECTED),
]


def test_a_tally_counts_each_decision():
    counts = tally(DECIDED)

    assert counts == Tally(proposed=7, approved=2, rejected=2, waiting=2, settled=1)
    assert counts.decided == 4


def test_actions_are_ordered_by_proposals_then_name():
    assert by_action(DECIDED) == [
        ("rollback", Tally(proposed=3, approved=2, rejected=1, waiting=0, settled=0)),
        ("disable_canary", Tally(proposed=2, approved=0, rejected=1, waiting=1, settled=0)),
        ("scale_up", Tally(proposed=2, approved=0, rejected=0, waiting=1, settled=1)),
    ]


def test_confident_and_rejected_is_the_last_rejected_first():
    def rejected(vid, confidence, minutes):
        return _record(vid, confidence=confidence, decision=Decision.REJECTED,
                       decided_at=None if minutes is None else ago(minutes=minutes))

    rows = [
        rejected("undated", 0.9, None), rejected("tied a", 0.9, 9), rejected("tied b", 0.9, 9),
        rejected("older", 0.95, 12), rejected("at the line", 0.7, 3),
        rejected("below", 0.69, 1), rejected("none given", None, 1),
        _record("approved", confidence=0.99, decision=Decision.APPROVED, decided_at=NOW),
    ]

    assert [p.verdict_id for p in confident_rejected(rows)] == [
        "at the line", "tied b", "tied a", "older", "undated"]
    assert [p.verdict_id for p in confident_rejected(reversed(rows))] == [
        "at the line", "tied b", "tied a", "older", "undated"]
    assert [p.verdict_id for p in confident_rejected(rows, threshold=0.95)] == ["older"]


# -- a simulator's decisions (opensrm-7hdo) -------------------------------------

@pytest.mark.parametrize("decide", [approval, rejection])
async def test_a_simulator_s_decision_is_known_from_the_reviewer_the_bench_recorded(decide):
    simulated = await _only(proposal("p"), decide("p", by="nthlayer-sim"))
    human = await _only(proposal("p"), decide("p", by="alice"))

    assert (simulated.simulated, human.simulated) == (True, False)


# The counts are what the screen is for, so these read its text: a number
# under the wrong word would pass every other test.
def test_the_screen_gives_the_totals_and_the_simulator_s_share():
    rows = [
        _record("1", decision=Decision.APPROVED, reviewer="nthlayer-sim"),
        _record("2", decision=Decision.REJECTED, reviewer="nthlayer-sim"),
        _record("3", decision=Decision.APPROVED, reviewer="alice"),
        _record("4", decision=Decision.WAITING),
    ]
    lines = render_track_record(TrackRecord(Range.WEEK, tuple(rows))).split("\n")

    assert lines[0] == "Track record   last 7 d   4 proposals"
    assert lines[1] == "Approved 2   Rejected 1   Waiting 1"
    assert lines[2] == "2 of 3 decisions were made by a simulator (nthlayer-sim)."
    assert "answer key" in lines[3]
    assert lines[-2].split() == ["By", "action", "proposed", "approved", "rejected", "waiting"]
    assert lines[-1].split() == ["rollback", "4", "2", "1", "1"]


def test_the_actions_are_a_table_that_fits_eighty_columns():
    text = render_track_record(TrackRecord(Range.DAY, (
        *DECIDED, *(_record(f"long {i}", action="a" * 500) for i in range(10)))))
    head, longest, *rows = text.split("\n")[3:]

    assert head == "By action                   proposed  approved  rejected  waiting  settled"
    assert rows == [
        "  rollback                         3         2         1        0        0",
        "  disable_canary                   2         0         1        1        0",
        "  scale_up                         2         0         0        1        1",
    ]
    assert longest.startswith("  aaa") and longest.split()[1:] == ["10", "0", "0", "10", "0"]
    assert len(longest) == len(head) < 78  # the panel's padding takes two


def test_one_is_written_as_one():
    rows = (_record("1", decision=Decision.APPROVED, reviewer="nthlayer-sim"),)
    lines = render_track_record(TrackRecord(Range.DAY, rows)).split("\n")

    assert lines[0].endswith("   1 proposal")
    assert lines[2] == "1 of 1 decision was made by a simulator (nthlayer-sim)."


def test_an_empty_range_says_there_are_no_proposals():
    lines = render_track_record(TrackRecord(Range.DAY)).split("\n")

    assert lines[0].endswith("   0 proposals")
    assert lines[-1] == "  (no proposals)"


def test_nothing_is_said_of_simulators_when_people_decided():
    rows = (_record("1", decision=Decision.APPROVED, reviewer="alice"),)

    assert "simulator" not in render_track_record(TrackRecord(Range.DAY, rows))


def test_a_decision_that_is_neither_is_named_only_when_there_is_one():
    settled = render_track_record(TrackRecord(Range.DAY, (_record(decision=Decision.SETTLED),)))
    waiting = render_track_record(TrackRecord(Range.DAY, (_record(),)))

    assert "Settled otherwise 1" in settled
    assert settled.split("\n")[-1].split() == ["rollback", "1", "0", "0", "0", "1"]
    assert "ettled" not in waiting


def test_a_cut_count_says_since_when():
    cut = render_track_record(TrackRecord(Range.ALL, (), counted_since=ago(days=3)))

    assert "2026-12-24 12:00 UTC" in cut
    assert "UTC" not in render_track_record(TrackRecord(Range.ALL))


def test_text_from_core_cannot_forge_a_line():
    forged = "x\n  forged  \x1b[2J"
    record = _record(action=forged, service=forged, decision=Decision.REJECTED, decided_at=NOW)

    row = rejected_line(record)
    text = render_track_record(TrackRecord(Range.DAY, (record,)))
    assert "\n" not in row and "\x1b" not in row + text
    assert not [line for line in text.split("\n") if line.startswith("  forged")]


def test_a_rejected_row_marks_a_simulator_and_names_no_person():
    def row(**fields):
        return rejected_line(_record(decision=Decision.REJECTED, decided_at=NOW, **fields))

    assert row(reviewer="nthlayer-sim") == (
        "payment-api   rollback at 0.82   rejected 2026-12-27 12:00 UTC by nthlayer-sim (simulated)")
    assert row(reviewer="alice") == "payment-api   rollback at 0.82   rejected 2026-12-27 12:00 UTC"


def test_a_rejected_row_says_what_core_did_not_record():
    row = rejected_line(_record(service=None, decision=Decision.REJECTED))

    assert row == "unknown service   rollback at 0.82   rejected at an unknown time"


def test_a_rejected_row_shortens_a_long_action_and_gives_the_time_in_utc():
    dublin_summer = datetime(2026, 7, 1, 0, 30, tzinfo=timezone(timedelta(hours=1)))
    row = rejected_line(_record(action="a" * 500, decided_at=dublin_summer))

    assert len(row) < 120
    assert row.endswith("rejected 2026-06-30 23:30 UTC")


# -- opening a proposal's case ------------------------------------------------

@pytest.mark.parametrize("incident", ["INC-2026-0001", "INC 2026 #1?"])
async def test_the_case_is_the_one_respond_named_for_the_incident(incident):
    core = Core(proposal("p", incident=incident),
                cases=({"id": "case-other"}, {"id": f"case-{incident}"}))
    (record,) = (await fetch_track_record(core, now=NOW)).proposals

    assert await find_case_id(core, record) == f"case-{incident}"


async def test_incidents_that_share_a_breach_each_open_their_own_case():
    """Respond opens a second incident on a snapshot that names an old breach
    and a new one (workers ``open_from_snapshot``)."""
    breaches = ({"id": "b1", "type": "quality_breach", "created_at": ago(hours=2).isoformat()},
                {"id": "b2", "type": "quality_breach", "created_at": ago(hours=2).isoformat()})
    core = Core(*breaches, proposal("a", parents=("b1",), incident="A"),
                proposal("b", parents=("b2", "b1"), incident="B"),
                cases=({"id": "case-A", "underlying_verdict": "b1", "service": "payment-api"},
                       {"id": "case-B", "underlying_verdict": "b2", "service": "payment-api"}))
    records = {p.verdict_id: p for p in (await fetch_track_record(core, now=NOW)).proposals}

    assert await find_case_id(core, records["a"]) == "case-A"
    assert await find_case_id(core, records["b"]) == "case-B"


async def test_a_proposal_whose_case_core_does_not_have_has_none():
    assert await find_case_id(Core(), _record(incident_id="A")) is None


@pytest.mark.parametrize("subject", [None, "x", {}, {"ref": ""}, {"ref": 7}])
async def test_a_proposal_that_names_no_incident_has_no_case(subject):
    core = Core()
    # Core keeps respond's type at the top level, which makes it a remediation.
    core.get_verdicts = AsyncMock(return_value=ok([proposal("p") | {"subject": subject}]))
    core.get_case = AsyncMock()
    (record,) = (await fetch_track_record(core, now=NOW)).proposals

    assert await find_case_id(core, record) is None
    core.get_case.assert_not_awaited()


@pytest.mark.parametrize(("answer", "error"), [
    (UNREACHABLE, CoreUnreachableError), (FAILED, TrackRecordError)])
async def test_a_failed_lookup_is_not_read_as_no_case(answer, error):
    core = AsyncMock(get_case=AsyncMock(return_value=answer))

    with pytest.raises(error):
        await find_case_id(core, _record(incident_id="A"))
