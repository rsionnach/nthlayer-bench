"""Tests for sre/remediation_approve.py (opensrm-bjay).

Fixture provenance:

- respond's verdicts, the case, core's read and core's override and outcome
  children: ``tests/remediation_fixtures.py`` (see its docstring).
- respond's reading of an approval: ``tests/respond_read.py``, a copy of
  nthlayer-workers ``respond/approval.py`` ``read_decision`` (5.4.0). Every
  approval child a test feeds in is either the Bench's own
  (``build_approval_verdict``) or that verdict varied in exactly the field
  ``read_decision`` checks.
- core's answers to ``POST /verdicts``: nthlayer-core server.py
  ``post_verdict`` (201 ``{"id"}``, 409 ``duplicate`` with the id in
  ``detail``, 422 ``verdict_invalid`` with ``fields`` and ``message``, 400
  ``invalid_json``), as CoreAPIClient wraps them; status 0 is the client's
  transport failure.
"""
from __future__ import annotations

import copy
import logging
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import httpx
import pytest
from core_read import outcome_child
from nthlayer_common.api_client import APIResult, CoreAPIClient
from nthlayer_common.verdicts import from_dict, to_dict
from remediation_fixtures import (
    CASE_ID,
    T0,
    a_case,
    at,
    chain,
    override_child_for,
    produced,
    proposed_target,
)
from respond_read import Decision, read_decision

from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.sre.remediation_approve import (
    INELIGIBLE_MESSAGES,
    OUTCOME_MESSAGES,
    RETRYABLE,
    ApproveOutcome,
    ApproveResult,
    ApproveTarget,
    approval_id,
    approve,
    approve_target,
    build_approval_verdict,
    describe_approval,
    load_approve_target,
    outcome_message,
)
from nthlayer_bench.sre.remediation_reject import (
    INELIGIBLE_MESSAGES as REJECT_INELIGIBLE_MESSAGES,
    Ineligible,
    build_reject_override,
)

NOW = T0 + timedelta(minutes=10)


def target_for(remediation: dict) -> ApproveTarget:
    return ApproveTarget(
        case_id=CASE_ID,
        remediation_id=remediation["id"],
        proposed_action="rollback",
        target="payment-api",
        service="payment-api",
    )


def approval_of(remediation: dict, *, reason: str = "go", reviewer: str = "op") -> dict:
    """The Bench's approval of ``remediation``, as core stores it."""
    return build_approval_verdict(target_for(remediation), reason, now=NOW, reviewer=reviewer)


def bench_reject_child(remediation: dict) -> dict:
    body = build_reject_override(proposed_target(remediation), "no", now=NOW, reviewer="op")
    return override_child_for(remediation["id"], body)


# ------------------------------------------------------------------ #
# approve_target                                                       #
# ------------------------------------------------------------------ #

class TestApproveTarget:
    def test_pending_proposal_qualifies(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(produced("triage", 1), rem)
        assert approve_target(CASE_ID, a_case(), rows) == target_for(rem)

    def test_leased_case_qualifies(self):
        rem = produced("remediation_proposed", 2)
        assert approve_target(CASE_ID, a_case("leased"), chain(rem)) == target_for(rem)

    @pytest.mark.parametrize("state", ["resolved", None])
    def test_case_not_open(self, state):
        rows = chain(produced("remediation_proposed", 2))
        assert approve_target(CASE_ID, a_case(state), rows) is Ineligible.CASE_NOT_OPEN

    def test_operator_note_after_the_proposal_does_not_hide_it(self):
        rem = produced("remediation_proposed", 2)
        note = to_dict(build_operator_note_verdict(a_case(), "looking at it"))
        note["created_at"] = at(5)
        assert approve_target(CASE_ID, a_case(), chain(rem, note)) == target_for(rem)

    def test_later_respond_step_is_not_a_proposal(self):
        rows = chain(produced("remediation_proposed", 1), produced("triage", 2))
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.NOT_REMEDIATION

    def test_remediation_without_an_action(self):
        rows = chain(produced("remediation_no_action", 2))
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.NO_PROPOSED_ACTION

    def test_no_respond_verdict(self):
        assert approve_target(CASE_ID, a_case(), chain()) is Ineligible.NO_RESPOND_VERDICT

    def test_rejected_by_the_bench_is_not_approvable(self):
        # reject_target still offers the resolve here (override_recorded);
        # approve must not, since respond's reject wins anyway.
        rem = produced("remediation_proposed", 2)
        rows = chain(rem, bench_reject_child(rem))
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    def test_settled_proposal_is_not_approvable(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem, outcome_child(rem["id"], "confirmed", created_at=at(5)))
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    @pytest.mark.parametrize("outcome", [
        {"status": None},
        {"status": "confirmed"},
        "pending",
    ], ids=["null-status", "confirmed", "not-a-mapping"])
    def test_outcome_respond_reads_as_settled_is_not_approvable(self, outcome):
        # Derived from respond's _outcome_status: an explicit status must be
        # "pending"; read_decision then answers SETTLED, never APPROVE.
        rem = produced("remediation_proposed", 2)
        rem["outcome"] = outcome
        rows = chain(rem)
        rows[1]["outcome"] = outcome  # core's read keeps a row with no outcome child as stored
        assert read_decision(rem["id"], rows[1], []).decision is Decision.SETTLED
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    @pytest.mark.parametrize("outcome", [None, {}, {"status": "pending"}],
                             ids=["absent", "no-status", "pending"])
    def test_outcome_respond_reads_as_pending_is_approvable(self, outcome):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem)
        if outcome is None:
            rows[1].pop("outcome", None)
        else:
            rows[1]["outcome"] = outcome
        assert read_decision(rem["id"], rows[1], []).decision is Decision.WAIT
        assert approve_target(CASE_ID, a_case(), rows) == target_for(rem)

    def test_already_approved_by_the_bench(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem, approval_of(rem))
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.ALREADY_APPROVED

    def test_already_approved_by_another_producer(self):
        # respond accepts an approval from any producer.
        rem = produced("remediation_proposed", 2)
        other = approval_of(rem)
        other["id"] = "approval-from-elsewhere"
        other["producer"] = {"system": "some-other-ui"}
        rows = chain(rem, other)
        assert read_decision(rem["id"], rows[1], rows[2:]).decision is Decision.APPROVE
        assert approve_target(CASE_ID, a_case(), rows) is Ineligible.ALREADY_APPROVED

    @pytest.mark.parametrize("vary", [
        lambda c: c.update(type="operator_note"),
        lambda c: c.update(parent_ids=["some-other-verdict"]),
        lambda c: c["judgment"].update(action="flag"),
    ], ids=["type", "parent", "action"])
    def test_child_respond_does_not_read_as_approval_does_not_block(self, vary):
        rem = produced("remediation_proposed", 2)
        child = approval_of(rem)
        vary(child)
        rows = chain(rem, child)
        assert read_decision(rem["id"], rows[1], rows[2:]).decision is Decision.WAIT
        assert approve_target(CASE_ID, a_case(), rows) == target_for(rem)

    def test_approval_of_an_older_proposal_does_not_block_the_newer(self):
        old = produced("remediation_proposed", 2)
        new = copy.deepcopy(old)
        new["id"] = old["id"] + "-2"
        new["created_at"] = at(4)
        rows = chain(old, approval_of(old), new)
        assert approve_target(CASE_ID, a_case(), rows) == target_for(new)

    def test_service_falls_back_to_the_case(self):
        rem = produced("remediation_proposed", 2)
        rem.pop("service", None)
        rem["subject"].pop("service", None)
        target = approve_target(CASE_ID, a_case(service="checkout-api"), chain(rem))
        assert isinstance(target, ApproveTarget) and target.service == "checkout-api"

    def test_remediation_service_wins_over_the_case(self):
        rem = produced("remediation_proposed", 2)
        assert rem["service"] == "payment-api"
        target = approve_target(CASE_ID, a_case(service="checkout-api"), chain(rem))
        assert isinstance(target, ApproveTarget) and target.service == "payment-api"

    def test_no_service_still_qualifies(self):
        # Only the override needs a service; an approval does not.
        rem = produced("remediation_proposed", 2)
        rem.pop("service", None)
        rem["subject"].pop("service", None)
        target = approve_target(CASE_ID, a_case(service=None), chain(rem))
        assert isinstance(target, ApproveTarget) and target.service is None


# ------------------------------------------------------------------ #
# build_approval_verdict: what respond reads                           #
# ------------------------------------------------------------------ #

class TestBuildApprovalVerdict:
    def test_respond_reads_it_as_an_approval(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem, approval_of(rem))
        read = read_decision(rem["id"], rows[1], rows[2:])
        assert (read.decision, read.approval_id, read.approved_by) == (
            Decision.APPROVE, approval_id(rem["id"]), "nthlayer-bench")

    def test_a_bench_reject_still_wins_over_it(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem, approval_of(rem), bench_reject_child(rem))
        assert read_decision(rem["id"], rows[1], rows[2:]).decision is Decision.REJECT

    def test_wire_shape(self):
        rem = produced("remediation_proposed", 2)
        v = approval_of(rem, reason="  go ahead  ", reviewer="hash123")
        assert v["id"] == f"approval-{rem['id']}"
        assert v["type"] == "approval"
        assert v["parent_ids"] == [rem["id"]]
        assert v["created_at"] == NOW.isoformat()
        assert v["subject"]["type"] == "custom" and v["subject"]["ref"] == rem["id"]
        assert v["judgment"]["action"] == "approve"
        assert v["judgment"]["reasoning"] == "go ahead"
        assert v["producer"]["system"] == "nthlayer-bench"
        assert v["metadata"]["custom"] == {
            "reviewer": "hash123",
            "proposed_action": "rollback",
            "target": "payment-api",
            "case_id": CASE_ID,
        }
        assert v["service"] == "payment-api"

    def test_core_required_fields_present(self):
        # nthlayer-core post_verdict refuses a body missing any of these.
        v = approval_of(produced("remediation_proposed", 2))
        assert all(v.get(k) for k in ("id", "type", "created_at"))

    def test_round_trips_through_common(self):
        v = approval_of(produced("remediation_proposed", 2))
        assert to_dict(from_dict(v)) == v

    def test_same_inputs_same_verdict(self):
        rem = produced("remediation_proposed", 2)
        assert approval_of(rem) == approval_of(rem)

    def test_blank_reviewer_falls_back(self):
        v = approval_of(produced("remediation_proposed", 2), reviewer="   ")
        assert v["metadata"]["custom"]["reviewer"] == "operator"

    def test_naive_now_refused(self):
        with pytest.raises(ValueError):
            build_approval_verdict(target_for(produced("remediation_proposed", 2)), "",
                                   now=datetime(2026, 12, 12, 10, 0))

    def test_model_text_escaped_in_summary(self):
        target = ApproveTarget(CASE_ID, "rem-1", "roll\nback\x1b[31m", "svc", None)
        summary = build_approval_verdict(target, "", now=NOW)["subject"]["summary"]
        assert "\n" not in summary and "\x1b" not in summary

    def test_long_summary_capped(self):
        target = ApproveTarget(CASE_ID, "rem-1", "x" * 500, None, None)
        summary = build_approval_verdict(target, "", now=NOW)["subject"]["summary"]
        assert len(summary) <= 120


class TestDescribeApproval:
    def test_parts_present_or_absent(self):
        assert describe_approval(ApproveTarget(CASE_ID, "r", "a", "t", "s")) == "a on t (s)"
        assert describe_approval(ApproveTarget(CASE_ID, "r", "a", None, None)) == "a"


# ------------------------------------------------------------------ #
# approve                                                              #
# ------------------------------------------------------------------ #

def _client(*answers: APIResult) -> AsyncMock:
    client = AsyncMock(spec=CoreAPIClient)
    client.submit_verdict.side_effect = list(answers)
    return client


class TestApprove:
    @pytest.mark.parametrize("answer, outcome", [
        (APIResult(ok=True, status_code=201, data={"id": "x"}), ApproveOutcome.APPROVED),
        (APIResult(ok=False, status_code=409, error="duplicate", detail={"id": "x"}),
         ApproveOutcome.ALREADY_APPROVED),
        (APIResult(ok=False, status_code=400, error="invalid_json"), ApproveOutcome.REFUSED),
        (APIResult(ok=False, status_code=0, error="connect failed"), ApproveOutcome.UNREACHABLE),
        (APIResult(ok=False, status_code=503, error="unavailable"), ApproveOutcome.UNREACHABLE),
    ], ids=["201", "409", "400", "transport", "503"])
    @pytest.mark.asyncio
    async def test_outcome_by_answer(self, answer, outcome):
        rem = produced("remediation_proposed", 2)
        verdict = approval_of(rem)
        client = _client(answer)
        result = await approve(client, target_for(rem), verdict)
        assert result.outcome is outcome
        client.submit_verdict.assert_awaited_once_with(verdict)

    @pytest.mark.asyncio
    async def test_refusal_carries_core_reason(self):
        rem = produced("remediation_proposed", 2)
        answer = APIResult(ok=False, status_code=422, error="verdict_invalid",
                           detail={"fields": ["relations"], "message": "bad"})
        result = await approve(_client(answer), target_for(rem), approval_of(rem))
        assert result.outcome is ApproveOutcome.REFUSED
        assert result.core_reason is not None and result.core_reason.startswith("verdict_invalid")

    @pytest.mark.asyncio
    async def test_logs_each_outcome(self, caplog):
        rem = produced("remediation_proposed", 2)
        with caplog.at_level(logging.INFO, logger="nthlayer_bench.sre.remediation_approve"):
            await approve(_client(APIResult(ok=True, status_code=201, data={})),
                          target_for(rem), approval_of(rem))
            await approve(_client(APIResult(ok=False, status_code=0, error="x")),
                          target_for(rem), approval_of(rem))
        assert [(r.levelno, r.args[2]) for r in caplog.records] == [
            (logging.INFO, "approved"), (logging.WARNING, "unreachable")]

    @pytest.mark.asyncio
    async def test_transport_exception_logged_and_raised(self, caplog):
        rem = produced("remediation_proposed", 2)
        client = AsyncMock(spec=CoreAPIClient)
        client.submit_verdict.side_effect = httpx.ReadError("boom")
        with caplog.at_level(logging.WARNING, logger="nthlayer_bench.sre.remediation_approve"):
            with pytest.raises(httpx.ReadError):
                await approve(client, target_for(rem), approval_of(rem))
        assert [(r.args[2], r.args[4]) for r in caplog.records] == [("exception", "ReadError")]


class TestLoadApproveTarget:
    @pytest.mark.asyncio
    async def test_reads_case_and_chain(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem)
        client = AsyncMock(spec=CoreAPIClient)
        client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case())
        client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=rows[0])
        client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=rows[1:])
        assert await load_approve_target(client, CASE_ID) == target_for(rem)


class TestMessages:
    def test_every_outcome_has_a_message(self):
        assert set(OUTCOME_MESSAGES) == set(ApproveOutcome)

    def test_every_ineligible_has_a_message(self):
        assert set(INELIGIBLE_MESSAGES) == set(Ineligible)

    def test_approve_speaks_of_approving_where_reject_speaks_of_rejecting(self):
        # The reasons a and x share differ in wording where they name the action.
        differs = {k for k in Ineligible if INELIGIBLE_MESSAGES[k] != REJECT_INELIGIBLE_MESSAGES[k]}
        assert {Ineligible.NO_PROPOSED_ACTION, Ineligible.NOT_PENDING} <= differs

    def test_only_what_core_did_not_take_is_retried(self):
        assert RETRYABLE == {ApproveOutcome.UNREACHABLE, ApproveOutcome.LEASE_UNANSWERED,
                             ApproveOutcome.CASE_BUSY,
                             ApproveOutcome.CASE_UNREAD}

    def test_core_reason_appended(self):
        severity, text = outcome_message(ApproveResult(ApproveOutcome.REFUSED, "why"))
        assert severity == "error" and text.endswith("why")
