"""Tests for sre/remediation_reject.py (opensrm-5rjv).

Fixture provenance: ``tests/remediation_fixtures.py`` (respond's verdicts
from the producer, core's read via ``tests/core_read.py``, core's case and
answers traced to nthlayer-core's store and server).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import logging

import httpx
import pytest
from core_read import outcome_child
from nthlayer_common.api_client import APIResult, CoreAPIClient
from nthlayer_common.overrides import OverrideEvent
from nthlayer_common.verdicts import Override, to_dict
from remediation_fixtures import (
    ANCHOR_ID,
    CASE_ID,
    T0,
    a_case,
    at,
    chain,
    override_child_for,
    produced,
    proposed_target,
)

from nthlayer_bench.sre.brief import AnchorVerdictMissingError, BriefError
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.sre.verdict_fields import confidence_of
from nthlayer_bench.sre.remediation_reject import (
    INELIGIBLE_MESSAGES,
    OUTCOME_MESSAGES,
    RETRYABLE,
    Ineligible,
    RejectOutcome,
    RejectResult,
    RejectTarget,
    build_reject_override,
    describe_proposal,
    load_reject_target,
    outcome_message,
    reject_and_close,
    reject_target,
)


# ------------------------------------------------------------------ #
# reject_target                                                        #
# ------------------------------------------------------------------ #

class TestRejectTarget:
    def test_newest_respond_remediation_with_a_proposal_qualifies(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(produced("triage", 1), rem)
        assert reject_target(CASE_ID, a_case(), rows) == proposed_target(rem)
        assert proposed_target(rem).resolution_id == f"override-{rem['id']}"

    def test_input_order_does_not_matter(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(produced("triage", 1), rem)
        assert reject_target(CASE_ID, a_case(), list(reversed(rows))) == proposed_target(rem)

    def test_leased_case_qualifies(self):
        rem = produced("remediation_proposed", 2)
        assert reject_target(CASE_ID, a_case("leased"), chain(rem)) == proposed_target(rem)

    @pytest.mark.parametrize("state", ["resolved", None, "escalated"])
    def test_case_not_open(self, state):
        rows = chain(produced("remediation_proposed", 2))
        assert reject_target(CASE_ID, a_case(state), rows) is Ineligible.CASE_NOT_OPEN

    def test_operator_note_after_the_proposal_does_not_hide_it(self):
        rem = produced("remediation_proposed", 2)
        note = to_dict(build_operator_note_verdict(a_case(), "looking at it"))
        note["created_at"] = at(5)
        assert reject_target(CASE_ID, a_case(), chain(rem, note)) == proposed_target(rem)

    def test_newest_respond_verdict_not_a_remediation(self):
        rows = chain(produced("remediation_proposed", 1), produced("triage", 2))
        assert reject_target(CASE_ID, a_case(), rows) is Ineligible.NOT_REMEDIATION

    def test_older_proposal_under_a_newer_degraded_remediation(self):
        rows = chain(produced("remediation_proposed", 1), produced("remediation_degraded", 2))
        assert reject_target(CASE_ID, a_case(), rows) is Ineligible.NO_PROPOSED_ACTION

    @pytest.mark.parametrize("name", ["remediation_no_action", "remediation_degraded"])
    def test_no_proposed_action(self, name):
        assert reject_target(CASE_ID, a_case(), chain(produced(name, 2))) is Ineligible.NO_PROPOSED_ACTION

    def test_no_respond_verdict(self):
        assert reject_target(CASE_ID, a_case(), chain()) is Ineligible.NO_RESPOND_VERDICT

    def test_already_overridden(self):
        rem = produced("remediation_proposed", 2)
        override = Override(by="operator", at=T0 + timedelta(minutes=3), action="reject")
        child = outcome_child(rem["id"], "overridden", created_at=at(3),
                              service="payment-api", override=override)
        assert reject_target(CASE_ID, a_case(), chain(rem, child)) is Ineligible.NOT_PENDING

    def test_benchs_own_reject_is_resolve_only(self):
        rem = produced("remediation_proposed", 2)
        body = build_reject_override(proposed_target(rem), "no", now=T0 + timedelta(minutes=3))
        rows = chain(rem, override_child_for(rem["id"], body))
        expected = RejectTarget(**{**proposed_target(rem).__dict__, "override_recorded": True})
        assert reject_target(CASE_ID, a_case(), rows) == expected

    def test_benchs_reject_superseded_by_a_later_outcome(self):
        rem = produced("remediation_proposed", 2)
        body = build_reject_override(proposed_target(rem), "no", now=T0 + timedelta(minutes=3))
        later = outcome_child(rem["id"], "confirmed", created_at=at(4), service="payment-api")
        rows = chain(rem, override_child_for(rem["id"], body), later)
        assert reject_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    @pytest.mark.parametrize(("field", "value"), [
        ("source_system", "slack"), ("source_system", None), ("corrected_action", "approve"),
    ])
    def test_someone_elses_override_is_not_finished(self, field, value):
        rem = produced("remediation_proposed", 2)
        body = build_reject_override(proposed_target(rem), "no", now=T0 + timedelta(minutes=3))
        body[field] = value
        rows = chain(rem, override_child_for(rem["id"], body))
        assert reject_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    def test_benchs_reject_on_a_resolved_case(self):
        rem = produced("remediation_proposed", 2)
        body = build_reject_override(proposed_target(rem), "no", now=T0 + timedelta(minutes=3))
        rows = chain(rem, override_child_for(rem["id"], body))
        assert reject_target(CASE_ID, a_case("resolved"), rows) is Ineligible.CASE_NOT_OPEN

    @pytest.mark.parametrize("status", ["confirmed", "expired"])
    def test_outcome_resolved(self, status):
        rem = produced("remediation_proposed", 2)
        child = outcome_child(rem["id"], status, created_at=at(3), service="payment-api")
        assert reject_target(CASE_ID, a_case(), chain(rem, child)) is Ineligible.NOT_PENDING

    def test_reversed_with_a_later_pending_outcome(self):
        # Core's /outcome takes outcome_status unvalidated (server.py
        # _outcome_child), so a pending outcome can follow an override: the
        # outcome in effect reads pending while derived.reversed stays true.
        rem = produced("remediation_proposed", 2)
        override = Override(by="someone", at=T0 + timedelta(minutes=3), action="reject")
        reversal = outcome_child(rem["id"], "overridden", created_at=at(3),
                                 service="payment-api", override=override)
        later = outcome_child(rem["id"], "pending", created_at=at(4), service="payment-api")
        rows = chain(rem, reversal, later)
        read = next(v for v in rows if v["id"] == rem["id"])
        assert (read["derived"]["reversed"], read["outcome"]["status"]) == (True, "pending")
        assert reject_target(CASE_ID, a_case(), rows) is Ineligible.NOT_PENDING

    def test_outcome_without_a_status_reads_pending(self):
        # nthlayer-common serialise.py from_dict: outcome_data.get("status", "pending").
        rem = produced("remediation_proposed", 2)
        rem["outcome"] = {}
        assert reject_target(CASE_ID, a_case(), chain(rem)) == proposed_target(rem)

    def test_verdict_with_no_outcome_reads_pending(self):
        rem = produced("remediation_proposed", 2)
        del rem["outcome"]
        assert reject_target(CASE_ID, a_case(), chain(rem)) == proposed_target(rem)

    def test_service_falls_back_to_the_case(self):
        rem = produced("remediation_proposed", 2)
        rem["service"] = None
        target = reject_target(CASE_ID, a_case(service="checkout"), chain(rem))
        assert isinstance(target, RejectTarget)
        assert target.service == "checkout"

    def test_no_service_anywhere(self):
        rem = produced("remediation_proposed", 2)
        rem["service"] = None
        assert reject_target(CASE_ID, a_case(service=None), chain(rem)) is Ineligible.NO_SERVICE

    def test_stored_decision_id_is_sent(self):
        rem = produced("remediation_proposed", 2)
        rem["decision_id"] = "dec-1"
        target = reject_target(CASE_ID, a_case(), chain(rem))
        assert isinstance(target, RejectTarget)
        assert target.decision_id == "dec-1"

    @pytest.mark.parametrize("confidence", [0, 0.0, 0.5, 1.0, 1])
    def test_a_confidence_is_read_up_to_both_ends_of_its_range(self, confidence):
        assert confidence_of({"judgment": {"confidence": confidence}}) == confidence

    @pytest.mark.parametrize("confidence", [True, float("nan"), 1.5, 10**400, -0.1, "0.8", None])
    def test_unusable_confidence_is_dropped(self, confidence):
        rem = produced("remediation_proposed", 2)
        rem["judgment"]["confidence"] = confidence
        target = reject_target(CASE_ID, a_case(), chain(rem))
        assert isinstance(target, RejectTarget)
        assert target.confidence is None

    @pytest.mark.parametrize("bad", [None, "x", [], {"custom": None}, {"custom": "x"}])
    def test_malformed_metadata(self, bad):
        rem = produced("remediation_proposed", 2)
        rem["metadata"] = bad
        assert reject_target(CASE_ID, a_case(), chain(rem)) is Ineligible.NO_PROPOSED_ACTION

    def test_newest_by_parsed_time_not_by_string(self):
        # "Z" sorts after "+00:00" as text; parsed, the triage is newer.
        rem = produced("remediation_proposed", 0)
        rem["created_at"] = "2026-12-12T10:00:00.900000+00:00"
        triage = produced("triage", 0)
        triage["created_at"] = "2026-12-12T10:00:01Z"
        assert reject_target(CASE_ID, a_case(), chain(rem, triage)) is Ineligible.NOT_REMEDIATION
        assert reject_target(CASE_ID, a_case(), chain(triage, rem)) is Ineligible.NOT_REMEDIATION

    @pytest.mark.parametrize("stamp", [None, "not a time", 5])
    def test_undated_respond_verdict_ranks_oldest(self, stamp):
        rem = produced("remediation_proposed", 2)
        triage = produced("triage", 0)
        triage["created_at"] = stamp
        assert reject_target(CASE_ID, a_case(), chain(triage, rem)) == proposed_target(rem)

    def test_naive_stamp_reads_as_utc(self):
        rem = produced("remediation_proposed", 2)
        triage = produced("triage", 0)
        triage["created_at"] = "2026-12-12T10:05:00"
        assert reject_target(CASE_ID, a_case(), chain(rem, triage)) is Ineligible.NOT_REMEDIATION

    def test_respond_row_without_id_is_skipped(self):
        rem = produced("remediation_proposed", 2)
        triage = produced("triage", 3)
        del triage["id"]
        assert reject_target(CASE_ID, a_case(), [*chain(rem), triage]) == proposed_target(rem)

    def test_malformed_rows_are_skipped(self):
        rem = produced("remediation_proposed", 2)
        rows = [*chain(rem), "junk", {"id": "x", "producer": "nthlayer-respond"}]
        assert reject_target(CASE_ID, a_case(), rows) == proposed_target(rem)


# ------------------------------------------------------------------ #
# build_reject_override                                                #
# ------------------------------------------------------------------ #

class TestBuildRejectOverride:
    def _target(self) -> RejectTarget:
        return proposed_target(produced("remediation_proposed", 2))

    def test_exact_body(self):
        target = self._target()
        assert build_reject_override(target, "  wrong service  ", now=T0) == {
            "decision_id": target.decision_id,
            "service": "payment-api",
            "corrected_action": "reject",
            "reviewer": "operator",
            "original_action": "rollback",
            "source_system": "nthlayer-bench",
            "timestamp": T0.isoformat(),
            "reason": "wrong service",
            "confidence_at_decision": 0.82,
        }

    def test_core_accepts_it_as_an_override_event(self):
        # What post_verdict_override does with the body: parse the ISO
        # timestamp, then OverrideEvent(**body).
        body = build_reject_override(self._target(), "no", now=T0)
        parsed = dict(body, timestamp=datetime.fromisoformat(body["timestamp"]))
        event = OverrideEvent(**parsed)
        assert (event.corrected_action, event.reviewer, event.reason) == ("reject", "operator", "no")

    def test_blank_reason_is_none(self):
        assert build_reject_override(self._target(), "   ", now=T0)["reason"] is None

    def test_blank_reviewer_falls_back(self):
        assert build_reject_override(self._target(), "", now=T0, reviewer=" ")["reviewer"] == "operator"

    def test_no_confidence_omits_the_field(self):
        target = RejectTarget(**{**self._target().__dict__, "confidence": None})
        assert "confidence_at_decision" not in build_reject_override(target, "", now=T0)

    def test_naive_now_refused(self):
        with pytest.raises(ValueError):
            build_reject_override(self._target(), "", now=T0.replace(tzinfo=None))


# ------------------------------------------------------------------ #
# reject_and_close                                                     #
# ------------------------------------------------------------------ #

def _client(override: APIResult, resolve: APIResult | None = None) -> AsyncMock:
    client = AsyncMock(spec=CoreAPIClient)
    client.apply_override.return_value = override
    client.resolve_case.return_value = resolve or APIResult(
        ok=True, status_code=200, data={"resolved": True})
    return client


OVERRIDDEN = APIResult(ok=True, status_code=200, data={"id": "x", "status": "overridden"})


class TestRejectAndClose:
    async def test_closes(self):
        target = proposed_target(produced("remediation_proposed", 2))
        body = build_reject_override(target, "no", now=T0)
        client = _client(OVERRIDDEN)
        assert (await reject_and_close(client, target, body)).outcome is RejectOutcome.CLOSED
        client.apply_override.assert_awaited_once_with(target.remediation_id, body)
        client.resolve_case.assert_awaited_once_with(CASE_ID, target.resolution_id)

    @pytest.mark.parametrize(("code", "error", "outcome"), [
        (409, "conflict", RejectOutcome.OVERRIDE_CONFLICT),
        (422, "override_not_open", RejectOutcome.PROPOSAL_NOT_PENDING),
        (422, "validation_error", RejectOutcome.PROPOSAL_NOT_PENDING),  # core < 4.6.0
        (404, "verdict_not_found", RejectOutcome.VERDICT_NOT_FOUND),
        (400, "decision_id_mismatch", RejectOutcome.REFUSED),
        (0, "connection_failed", RejectOutcome.UNREACHABLE),
        (500, "internal_error", RejectOutcome.UNREACHABLE),
    ])
    async def test_override_refused_leaves_the_case(self, code, error, outcome):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(APIResult(ok=False, status_code=code, error=error))
        assert (await reject_and_close(client, target, {})).outcome is outcome
        client.resolve_case.assert_not_awaited()

    async def test_case_already_resolved_with_our_override(self):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(OVERRIDDEN, APIResult(
            ok=False, status_code=409, error="already_resolved",
            detail={"id": CASE_ID, "resolution_id": target.resolution_id}))
        assert (await reject_and_close(client, target, {})).outcome is RejectOutcome.CLOSED

    async def test_case_already_resolved_by_someone_else(self):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(OVERRIDDEN, APIResult(
            ok=False, status_code=409, error="already_resolved",
            detail={"id": CASE_ID, "resolution_id": "vrd-other"}))
        assert (await reject_and_close(client, target, {})).outcome is RejectOutcome.ALREADY_CLOSED

    async def test_recorded_override_only_resolves(self):
        target = RejectTarget(**{**proposed_target(produced("remediation_proposed", 2)).__dict__,
                                 "override_recorded": True})
        client = _client(OVERRIDDEN)
        assert (await reject_and_close(client, target, None)).outcome is RejectOutcome.CLOSED
        client.apply_override.assert_not_awaited()
        client.resolve_case.assert_awaited_once_with(CASE_ID, target.resolution_id)

    async def test_missing_body_refused(self):
        target = proposed_target(produced("remediation_proposed", 2))
        with pytest.raises(ValueError):
            await reject_and_close(_client(OVERRIDDEN), target, None)

    async def test_case_gone_is_not_retryable(self):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(OVERRIDDEN, APIResult(ok=False, status_code=404, error="not_found"))
        assert (await reject_and_close(client, target, {})).outcome is RejectOutcome.CASE_NOT_FOUND
        assert RejectOutcome.CASE_NOT_FOUND not in RETRYABLE

    @pytest.mark.parametrize("code", [0, 500, 503])
    async def test_resolve_failed(self, code):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(OVERRIDDEN, APIResult(ok=False, status_code=code, error="x"))
        assert (await reject_and_close(client, target, {})).outcome is RejectOutcome.CASE_NOT_RESOLVED


class TestCoreReason:
    """Core's refusal reason reaches the operator and the log. Shapes from
    nthlayer-core server.py post_verdict_override and common api_client
    (error = body["error"], or the raw text when the body is not JSON)."""

    async def _refused(self, **answer):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(APIResult(ok=False, status_code=400, **answer))
        return await reject_and_close(client, target, {})

    async def test_decision_id_mismatch(self):
        result = await self._refused(
            error="decision_id_mismatch",
            detail={"path": "vrd-1", "body": "vrd-2"})
        assert result == RejectResult(
            RejectOutcome.REFUSED, "decision_id_mismatch: path=vrd-1, body=vrd-2")

    async def test_detail_string(self):
        # Defensive: common's api_client passes body["detail"] on as it
        # came, of any JSON type, though core's only REFUSED answer today
        # (400 decision_id_mismatch) sends a mapping.
        result = await self._refused(error="validation_error", detail="bad timestamp")
        assert result.core_reason == "validation_error: bad timestamp"

    # Common's api_client passes body["detail"] on as any JSON type
    # (nthlayer-common api_client.py, detail = body.get("detail")); only a
    # non-empty mapping or string is shown, so these give the error alone.
    @pytest.mark.parametrize("detail", [["x"], 1, True, 1.5])
    async def test_other_json_detail_is_not_shown(self, detail):
        result = await self._refused(error="validation_error", detail=detail)
        assert result.core_reason == "validation_error"

    async def test_no_reason(self):
        assert (await self._refused()).core_reason is None

    async def test_non_json_body_is_escaped_and_capped(self):
        # Common keeps at most 500 characters of a non-JSON body (api_client).
        result = await self._refused(error="<html>\n" + "x" * 493)
        assert "\n" not in result.core_reason
        assert result.core_reason.startswith("<html>\\n")
        assert len(result.core_reason) == 200 and result.core_reason.endswith("…")

    async def test_cap_never_splits_an_escape(self):
        result = await self._refused(error="e" * 196 + "\x1b[2J")
        assert result.core_reason == "e" * 196 + "…"

    @pytest.mark.parametrize(("code", "error"), [
        (409, "conflict"), (404, "verdict_not_found"),
        (0, "connection_failed"), (500, "internal_error"),
    ])
    async def test_only_a_refusal_carries_a_reason(self, code, error):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(APIResult(ok=False, status_code=code, error=error, detail={"k": "v"}))
        assert (await reject_and_close(client, target, {})).core_reason is None

    # Core's 422 shapes (nthlayer-core server.py post_verdict_override and
    # _parse_json_body; the str detail is common OverrideEvent.__post_init__):
    # OVERRIDE_NOT_OPEN is override_not_open with no detail since core 4.6.0
    # [opensrm-921s], a validation_error with no detail before it.
    @pytest.mark.parametrize(("error", "detail", "outcome", "reason"), [
        ("override_not_open", None, RejectOutcome.PROPOSAL_NOT_PENDING, None),
        # Decided by the code: a detail core might add later changes nothing.
        ("override_not_open", "outcome is confirmed", RejectOutcome.PROPOSAL_NOT_PENDING, None),
        ("validation_error", None, RejectOutcome.PROPOSAL_NOT_PENDING, None),
        ("validation_error", "OverrideEvent.reviewer is required (spec § 4)", RejectOutcome.REFUSED,
         "validation_error: OverrideEvent.reviewer is required (spec § 4)"),
        ("invalid_json", {"message": "Request body must be a JSON object"}, RejectOutcome.REFUSED,
         "invalid_json: message=Request body must be a JSON object"),
        # An empty detail is no detail: _core_reason would show nothing of it.
        ("validation_error", "", RejectOutcome.PROPOSAL_NOT_PENDING, None),
        ("validation_error", {}, RejectOutcome.PROPOSAL_NOT_PENDING, None),
        # Nor is a detail of another JSON type (common passes any through).
        ("validation_error", ["x"], RejectOutcome.PROPOSAL_NOT_PENDING, None),
        ("validation_error", True, RejectOutcome.PROPOSAL_NOT_PENDING, None),
        # Only validation_error had the legacy no-detail meaning; any other
        # 422 without a detail is a refusal, shown by its code.
        ("invalid_json", None, RejectOutcome.REFUSED, "invalid_json"),
        ("something_new", None, RejectOutcome.REFUSED, "something_new"),
        (None, None, RejectOutcome.REFUSED, None),
    ])
    async def test_422_is_split_by_code_then_detail(self, error, detail, outcome, reason):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(APIResult(ok=False, status_code=422, error=error, detail=detail))
        result = await reject_and_close(client, target, {})
        assert (result.outcome, result.core_reason) == (outcome, reason)
        client.resolve_case.assert_not_awaited()

    def test_message_names_core_reason(self):
        severity, message = outcome_message(RejectResult(RejectOutcome.REFUSED, "decision_id_mismatch"))
        assert severity == OUTCOME_MESSAGES[RejectOutcome.REFUSED][0]
        assert message.startswith(OUTCOME_MESSAGES[RejectOutcome.REFUSED][1])
        assert message.endswith("decision_id_mismatch")

    def test_message_without_reason_is_the_table_entry(self):
        for outcome in RejectOutcome:
            assert outcome_message(RejectResult(outcome)) == OUTCOME_MESSAGES[outcome]


class TestLogging:
    async def _logged(self, caplog, client, target, body):
        with caplog.at_level(logging.INFO, logger="nthlayer_bench.sre.remediation_reject"):
            result = await reject_and_close(client, target, body)
        (record,) = [r for r in caplog.records if r.name == "nthlayer_bench.sre.remediation_reject"]
        return result, record

    async def test_closed_logs_info(self, caplog):
        target = proposed_target(produced("remediation_proposed", 2))
        result, record = await self._logged(caplog, _client(OVERRIDDEN), target, {})
        assert record.levelno == logging.INFO
        assert record.args == (CASE_ID, target.remediation_id, "closed", False, None, None)

    async def test_refused_logs_warning_with_reason(self, caplog):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(APIResult(ok=False, status_code=400, error="decision_id_mismatch"))
        result, record = await self._logged(caplog, client, target, {})
        assert record.levelno == logging.WARNING
        assert record.args == (
            CASE_ID, target.remediation_id, "refused", False, "decision_id_mismatch", None)

    @pytest.mark.parametrize("resolve", [
        APIResult(ok=False, status_code=503, error="x"),
        APIResult(ok=False, status_code=409, error="already_resolved",
                  detail={"resolution_id": "vrd-other"}),
    ])
    async def test_resolve_only_failures_log_warning(self, caplog, resolve):
        target = RejectTarget(**{**proposed_target(produced("remediation_proposed", 2)).__dict__,
                                 "override_recorded": True})
        result, record = await self._logged(caplog, _client(OVERRIDDEN, resolve), target, None)
        assert record.levelno == logging.WARNING
        assert record.args[2:4] == (result.outcome.value, True)

    async def test_transport_exception_is_logged_and_raised(self, caplog):
        target = proposed_target(produced("remediation_proposed", 2))
        client = _client(OVERRIDDEN)
        client.apply_override.side_effect = httpx.ReadError("reset")
        with caplog.at_level(logging.INFO), pytest.raises(httpx.ReadError):
            await reject_and_close(client, target, {})
        (record,) = [r for r in caplog.records if r.name == "nthlayer_bench.sre.remediation_reject"]
        assert record.levelno == logging.WARNING
        # core_reason stays None: the exception is the client's, not core's words.
        assert record.args == (CASE_ID, target.remediation_id, "exception", False, None, "ReadError")

    async def test_exception_log_escapes_ids(self, caplog):
        target = RejectTarget(**{**proposed_target(produced("remediation_proposed", 2)).__dict__,
                                 "case_id": "case-1\nforged", "remediation_id": "vrd\x1b[2J"})
        client = _client(OVERRIDDEN)
        client.apply_override.side_effect = httpx.ReadError("reset")
        with caplog.at_level(logging.INFO), pytest.raises(httpx.ReadError):
            await reject_and_close(client, target, {})
        (record,) = [r for r in caplog.records if r.name == "nthlayer_bench.sre.remediation_reject"]
        assert record.args[:2] == ("case-1\\nforged", "vrd\\x1b[2J")

    async def test_ids_are_escaped_in_the_log(self, caplog):
        target = RejectTarget(**{**proposed_target(produced("remediation_proposed", 2)).__dict__,
                                 "case_id": "case-1\nforged", "remediation_id": "vrd\x1b[2J"})
        result, record = await self._logged(caplog, _client(OVERRIDDEN), target, {})
        assert record.args[:2] == ("case-1\\nforged", "vrd\\x1b[2J")

    async def test_missing_body_logs_nothing(self, caplog):
        target = proposed_target(produced("remediation_proposed", 2))
        with caplog.at_level(logging.INFO), pytest.raises(ValueError):
            await reject_and_close(_client(OVERRIDDEN), target, None)
        assert not [r for r in caplog.records if r.name == "nthlayer_bench.sre.remediation_reject"]


# ------------------------------------------------------------------ #
# load_reject_target                                                   #
# ------------------------------------------------------------------ #

class TestLoadRejectTarget:
    async def test_reads_case_anchor_and_descendants(self):
        rem = produced("remediation_proposed", 2)
        rows = chain(rem)
        client = AsyncMock(spec=CoreAPIClient)
        client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case())
        client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=rows[0])
        client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=rows[1:])
        assert await load_reject_target(client, CASE_ID) == proposed_target(rem)
        client.get_descendants.assert_awaited_once_with(ANCHOR_ID)

    @pytest.mark.parametrize(("case", "descendants"), [
        (["not", "a", "case"], []),
        (None, []),
        ("__case__", {"not": "a list"}),
    ])
    async def test_malformed_core_answers(self, case, descendants):
        client = AsyncMock(spec=CoreAPIClient)
        client.get_case.return_value = APIResult(
            ok=True, status_code=200, data=a_case() if case == "__case__" else case)
        client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=chain()[0])
        client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=descendants)
        with pytest.raises(BriefError):
            await load_reject_target(client, CASE_ID)

    async def test_case_without_anchor(self):
        client = AsyncMock(spec=CoreAPIClient)
        client.get_case.return_value = APIResult(
            ok=True, status_code=200, data=a_case(underlying_verdict=None))
        with pytest.raises(AnchorVerdictMissingError):
            await load_reject_target(client, CASE_ID)


# ------------------------------------------------------------------ #
# Messages                                                             #
# ------------------------------------------------------------------ #

class TestMessages:
    def test_every_reason_and_outcome_has_a_message(self):
        assert set(INELIGIBLE_MESSAGES) == set(Ineligible)
        assert set(OUTCOME_MESSAGES) == set(RejectOutcome)
        assert {sev for sev, _ in OUTCOME_MESSAGES.values()} <= {"information", "warning", "error"}

    def test_only_unfinished_writes_are_retried(self):
        assert RETRYABLE == {RejectOutcome.UNREACHABLE, RejectOutcome.CASE_NOT_RESOLVED,
                             RejectOutcome.LEASE_UNANSWERED, RejectOutcome.CASE_BUSY,
                             RejectOutcome.CASE_UNREAD}

    def test_model_text_cannot_add_a_line(self):
        target = RejectTarget(case_id=CASE_ID, remediation_id="r", decision_id="r",
                              service="svc", proposed_action="rollback\nfake",
                              target="api\r", confidence=None)
        line = describe_proposal(target)
        assert "\n" not in line and "\r" not in line

    def test_no_target(self):
        target = RejectTarget(case_id=CASE_ID, remediation_id="r", decision_id="r",
                              service="svc", proposed_action="rollback",
                              target=None, confidence=None)
        assert describe_proposal(target) == "rollback (svc)"
