"""What the Bench reads on a case, against what respond, measure and correlate
really write (tests/case_fixtures.py)."""
from __future__ import annotations

import pytest
from case_fixtures import Core
from nthlayer_common.verdicts import to_dict
from track_record_fixtures import approval, rejection

from nthlayer_bench.sre.brief import build_paging_brief, render_brief
from nthlayer_bench.sre.post_incident import build_post_incident_review
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict, fetch_operator_notes
from nthlayer_bench.sre.remediation_approve import load_approve_target
from nthlayer_bench.sre.remediation_proposal import Ineligible
from nthlayer_bench.sre.remediation_reject import load_reject_target
from nthlayer_bench.sre.verdict_fields import own_chain, triggers_outside_chain


@pytest.mark.parametrize("scenario", ["ordinary", "infrastructure"])
async def test_the_brief_shows_what_respond_found_and_proposes(scenario):
    core = Core(scenario)
    (case,) = core.cases
    brief = await build_paging_brief(core.client, case["id"])
    assert (brief.state, brief.awaiting, brief.handed_over) == ("remediation_proposed", [], False)
    assert (brief.severity, brief.blast_radius) == (2, ["payment-api"])
    assert brief.likely_cause == "The breach began after deploy 2."
    assert brief.cause_confidence == 0.8
    assert (brief.recommended_action, brief.recommended_target) == ("rollback", "payment-api")
    assert brief.summary == "Reversals doubled; rollback may help."  # not the subject's summary
    # A proposal says how far respond has come: no status line.
    assert render_brief(brief).split("\n")[1:3] == ["", f"What's happening: {brief.summary}"]


async def test_the_review_words_a_verdict_by_its_subject_summary():
    core = Core("ordinary")
    review = await build_post_incident_review(core.client, core.cases[0]["id"])
    (triage,) = [e for e in review.timeline if e.role == "triage"]
    assert triage.summary == core.of(core.cases[0], "triage")["subject"]["summary"]
    assert triage.summary.startswith("SEV-2: ")
    assert (triage.actor, triage.confidence) == ("nthlayer-respond", 0.7)


async def test_a_new_case_shows_the_breach_as_measure_worded_it():
    """measure's breach verdict has a subject summary and no reasoning."""
    core = Core("ordinary")
    core.verdicts = core.verdicts[:1]
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.state == "minimal"
    assert brief.summary == "reversal_rate breach on payment-api: 0.12 vs target 0.05"
    assert brief.triggers_outside_chain == frozenset()


async def test_the_brief_names_what_opened_the_incident():
    core = Core("ordinary")
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.triggers_outside_chain == {core.assessments[0]["id"]}  # the breach is in the chain


@pytest.mark.parametrize("scenario, result", [
    ("approved_and_run", "executed: rollback on payment-api"),
    ("approved_and_failed", "approved action failed (execution_failed): rollback on payment-api"),
])
async def test_after_an_approval_the_brief_says_what_became_of_the_action(scenario, result):
    core = Core(scenario)
    (case,) = core.cases
    brief = await build_paging_brief(core.client, case["id"])
    assert (brief.state, brief.approval_result) == ("remediation_proposed", result)
    assert (brief.recommended_action, brief.recommended_target) == (None, None)
    text = render_brief(brief)
    assert f"Approval result: {result}" in text
    assert "Recommended" not in text
    for load in (load_approve_target, load_reject_target):  # nothing left to decide
        assert await load(core.client, case["id"]) is Ineligible.NO_PROPOSED_ACTION


async def test_an_approval_result_with_no_summary_is_still_not_a_proposal():
    core = Core("approved_and_run")
    core.verdicts[-1]["subject"]["summary"] = None
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.approval_result == "not described"


async def test_an_approved_action_that_has_not_run_is_still_the_recommendation():
    core = Core("approved_and_run")
    core.verdicts.pop()
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.approval_result, brief.recommended_action) == (None, "rollback")


@pytest.mark.parametrize("scenario, failed, summary", [
    ("triage_failed", ["triage"], "reversal_rate breach on payment-api: 0.12 vs target 0.05"),
    ("infrastructure_triage_failed", ["triage"], "Correlation snapshot: 1 event(s) on payment-api"),
    ("investigation_failed", ["investigation"], "Reversals doubled; rollback may help."),
    ("investigation_and_communication_failed", ["investigation", "communication"],
     "Reversals doubled; rollback may help."),
])
async def test_when_an_agent_failed_the_operator_is_told_which_and_to_take_over(scenario, failed, summary):
    """The agent's own error is neither what is happening nor the cause, and
    no other agent is still to come."""
    core = Core(scenario)
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.failed, brief.awaiting, brief.summary) == (failed, [], summary)
    assert brief.handed_over
    assert (brief.likely_cause, brief.cause_confidence) == (None, None)
    lines = render_brief(brief).split("\n")
    assert f"Status: {', '.join(failed)} failed" in lines  # not "investigation_complete"
    assert "Likely cause: not known" in lines
    assert "Recommended: manual intervention required" in lines
    assert "degraded" not in render_brief(brief)


async def test_a_failed_communication_leaves_the_cause_and_no_proposal_to_wait_for():
    core = Core("communication_failed")
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.state, brief.awaiting, brief.failed) == ("investigation_complete", [], ["communication"])
    lines = render_brief(brief).split("\n")
    assert "Status: communication failed" in lines
    assert "Likely cause: The breach began after deploy 2. (confidence: 0.80)" in lines
    assert "Recommended: manual intervention required" in lines


async def test_a_failed_remediation_leaves_the_cause_and_says_it_failed():
    core = Core("remediation_failed")
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.state, brief.failed) == ("remediation_proposed", ["remediation"])
    lines = render_brief(brief).split("\n")
    assert "Status: remediation failed" in lines
    assert "Likely cause: The breach began after deploy 2. (confidence: 0.80)" in lines
    assert "Recommended: manual intervention required" in lines


async def test_nothing_is_awaited_after_a_failed_remediation_even_with_a_verdict_missing():
    """respond goes on when core does not store a verdict, and hangs the next
    one off the last that was stored."""
    core = Core("remediation_failed")
    case = core.cases[0]
    for later in ("communication", "remediation"):
        core.of(case, later)["parent_ids"] = [core.of(case, "triage")["id"]]
    core.verdicts = [v for v in core.verdicts if v["type"] != "investigation"]
    brief = await build_paging_brief(core.client, case["id"])
    assert (brief.state, brief.awaiting) == ("triage_complete", [])
    lines = render_brief(brief).split("\n")
    assert "Status: remediation failed" in lines
    assert "Recommended: manual intervention required" in lines


async def test_an_agent_that_answered_after_it_failed_did_not_fail():
    core = Core("ordinary")
    triage = core.of(core.cases[0], "triage")
    core.verdicts.append({**triage, "id": "earlier", "created_at": "2020-01-01T00:00:00+00:00",
                          "judgment": {**triage["judgment"], "tags": ["degraded"]}})
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.failed == []
    assert "Status" not in render_brief(brief)


async def test_an_investigation_still_running_when_communication_failed_is_awaited():
    """They are one step, and each stores its verdict as it ends."""
    core = Core("communication_failed")
    case, (communication,) = core.cases[0], [v for v in core.verdicts if v["type"] == "communication"]
    communication["parent_ids"] = [core.of(case, "triage")["id"]]
    core.verdicts = [v for v in core.verdicts if v["type"] != "investigation"]
    brief = await build_paging_brief(core.client, case["id"])
    assert (brief.state, brief.awaiting) == ("triage_complete", ["investigation"])
    lines = render_brief(brief).split("\n")
    assert "Status: communication failed (awaiting: investigation)" in lines
    assert "Likely cause: Investigation in progress" in lines
    assert "Recommended: manual intervention required" in lines


@pytest.mark.parametrize("briefing", [None, "", 7, ["x"]])
async def test_a_failed_triage_on_a_case_with_no_briefing_shows_no_error_as_the_summary(briefing):
    core = Core("infrastructure_triage_failed")
    core.cases[0]["briefing"] = briefing
    assert (await build_paging_brief(core.client, core.cases[0]["id"])).summary == ""


async def test_an_investigation_with_no_reasoning_gives_its_root_cause():
    """Both default to "" (workers respond/agents/investigation.py)."""
    core = Core("ordinary")
    investigation = core.of(core.cases[0], "investigation")
    investigation["judgment"]["reasoning"] = ""
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert brief.likely_cause == "deploy 2 changed the model"
    investigation["metadata"]["custom"]["result"]["root_cause"] = ""
    core.verdicts = [v for v in core.verdicts if v["type"] != "remediation"]
    brief = await build_paging_brief(core.client, core.cases[0]["id"])
    assert (brief.likely_cause, brief.awaiting) == (None, ["remediation"])
    assert "Likely cause: not known" in render_brief(brief).split("\n")


# -- two cases anchored on one breach (opensrm-ohn6) --------------------------

@pytest.fixture(params=[(0, "rollback"), (1, "scale_up")], ids=["first case", "second case"])
def shared(request):
    core = Core("shared_breach")
    first, second = core.cases
    assert first["underlying_verdict"] == second["underlying_verdict"]
    index, action = request.param
    return core, core.cases[index], core.cases[1 - index], action


@pytest.mark.parametrize("newest", ["its own", "the other's"])
async def test_each_case_offers_its_own_proposal_only(shared, newest):
    core, case, other, action = shared
    last = case if newest == "its own" else other
    core.of(last, "remediation")["created_at"] = "2099-01-01T00:00:00+00:00"
    own = core.of(case, "remediation")["id"]
    for load in (load_approve_target, load_reject_target):
        target = await load(core.client, case["id"])
        assert (target.remediation_id, target.proposed_action) == (own, action)
    brief = await build_paging_brief(core.client, case["id"])
    assert brief.recommended_action == action
    assert action in brief.summary


async def test_only_the_case_correlate_opened_names_its_snapshot(shared):
    core, case, _, action = shared
    brief = await build_paging_brief(core.client, case["id"])
    named = {"rollback": set(), "scale_up": {"vrd-breach-2", core.assessments[0]["id"]}}[action]
    assert brief.triggers_outside_chain == named  # the fallback's case names only the breach it is anchored on


@pytest.mark.parametrize("decide", [approval, rejection])
async def test_the_review_leaves_out_the_other_case_and_what_was_decided_on_it(shared, decide):
    core, case, other, _ = shared
    core.verdicts += [decide(core.of(c, "remediation")["id"]) for c in (case, other)]
    core.of(other, "triage")["metadata"]["custom"]["result"]["severity"] = 4
    core.of(other, "triage")["created_at"] = "2099-01-01T00:00:00+00:00"
    review = await build_post_incident_review(core.client, case["id"])
    decision = decide(core.of(case, "remediation")["id"])["id"]
    assert {e.verdict_id for e in review.timeline} == {
        "vrd-breach-1", decision,
        *(core.of(case, t)["id"] for t in ("triage", "investigation", "communication", "remediation"))}
    assert review.severity == 2


async def test_a_note_is_shown_on_the_case_it_was_written_on(shared):
    core, case, other, _ = shared
    for on, text in ((case, "mine"), (other, "theirs")):
        core.verdicts.append(to_dict(build_operator_note_verdict(on, text)))
    assert [n.text for n in await fetch_operator_notes(core.client, case["id"])] == ["mine"]


def _row(vid: str, *parents: object, **fields) -> dict:
    return {"id": vid, "type": "custom", "parent_ids": list(parents), **fields}


def _by_respond(vid: str, *parents: object, incident: object) -> dict:
    return _row(vid, *parents, producer={"system": "nthlayer-respond"}, subject={"ref": incident})


def _kept(*rows) -> list[str]:
    return [v["id"] for v in own_chain("case-INC-1", list(rows))]


def test_what_hangs_off_another_case_goes_with_it_however_deep_and_in_any_order():
    assert _kept(_row("grandchild", "child"), _row("child", "theirs"),
                 _by_respond("theirs", "breach", incident="INC-2"), _row("breach")) == ["breach"]


def test_a_row_with_a_parent_in_this_case_stays():
    rows = [_row("breach"), _by_respond("mine", "breach", incident="INC-1"),
            _by_respond("theirs", "breach", incident="INC-2")]
    assert _kept(*rows, _row("both", "mine", "theirs")) == ["breach", "mine", "both"]
    # A parent that is not in the chain (a snapshot) says nothing.
    assert _kept(*rows, _row("odd", "theirs", "csn-1")) == ["breach", "mine"]
    assert _kept(*rows, _row("loose", "csn-1")) == ["breach", "mine", "loose"]


@pytest.mark.parametrize("ref", [None, "", 7, ["INC-2"]])
def test_a_respond_verdict_that_names_no_incident_is_not_taken_for_anothers(ref):
    assert _kept(_by_respond("odd", incident=ref)) == ["odd"]


def test_a_breach_that_names_its_slo_is_not_taken_for_another_case():
    assert _kept(_row("breach", subject={"ref": "payment-api:reversal_rate"},
                      producer={"system": "nthlayer-measure"})) == ["breach"]


@pytest.mark.parametrize("parents", [None, "theirs", 7, [None, {"a": 1}]])
def test_parents_that_cannot_be_read_drop_nothing(parents):
    rows = [_by_respond("theirs", incident="INC-2"), {"id": "odd", "parent_ids": parents}, "text", None]
    assert _kept(*rows) == ["odd"]


def test_what_opened_another_incident_is_not_named():
    rows = [{**_by_respond("mine", incident="INC-1"), "lineage": {"context": ["a", "b"]}},
            {**_by_respond("theirs", incident="INC-2"), "lineage": {"context": ["c"]}},
            {**_row("breach"), "lineage": {"context": ["d"]}}]
    assert triggers_outside_chain("case-INC-1", rows) == {"a", "b"}


def test_what_the_chain_holds_is_not_named():
    """Core holds it as a verdict, so it is not the snapshot."""
    rows = [_row("breach"), {**_by_respond("mine", incident="INC-1"),
                             "lineage": {"context": ["breach", "another breach", "snapshot"]}}]
    assert triggers_outside_chain("case-INC-1", rows) == {"another breach", "snapshot"}


@pytest.mark.parametrize("context", [None, 7, "csn-1", {"csn-1": 1}, [None, 7, ["csn-1"]]])
def test_a_context_that_is_not_a_list_of_ids_names_nothing(context):
    row = {**_by_respond("mine", incident="INC-1"), "lineage": {"context": context}}
    assert triggers_outside_chain("case-INC-1", [row]) == frozenset()
