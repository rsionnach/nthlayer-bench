"""Tests for ``nthlayer_bench.sre.decision_lease`` and the approve and reject
that go through it (opensrm-o6c5).

Core is ``deciding_core.DecidingCore``, traced to core there; two Benches are
two clients of it.
"""
from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import sys
import time
from dataclasses import replace
from datetime import datetime, timezone

import httpx
import pytest
from deciding_core import LEASE, LEASE_NAME, DecidingCore, a_reject, an_approval
from nthlayer_common.api_client import APIResult, CoreAPIClient
from remediation_fixtures import CASE_ID, produced

from nthlayer_bench.sre import decision_lease, remediation_approve, remediation_reject
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.decision_lease import NotSent, NotSentReason, decide_once, lease_name
from nthlayer_bench.sre.remediation_approve import (
    ApproveOutcome,
    ApproveResult,
    approve_once,
)
from nthlayer_bench.sre.remediation_approve import outcome_message as approve_message
from nthlayer_bench.sre.remediation_proposal import Ineligible
from nthlayer_bench.sre.remediation_reject import (
    RejectOutcome,
    RejectResult,
    reject_once,
)
from nthlayer_bench.sre.remediation_reject import outcome_message as reject_message

WRITES = {"submit_verdict", "apply_override", "resolve_case"}


def writes(core: DecidingCore) -> list[tuple[str, str]]:
    return [call for call in core.calls if call[1] in WRITES]


# ------------------------------------------------------------------ #
# Two operators on one case                                            #
# ------------------------------------------------------------------ #

class TestTwoOperators:
    @pytest.mark.parametrize("approve_first", [True, False])
    async def test_at_once_only_one_decision_lands(self, approve_first):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        approval, reject = await an_approval(one), await a_reject(two)
        decisions = [approve_once(one, *approval), reject_once(two, *reject)]
        results = await asyncio.gather(*(decisions if approve_first else reversed(decisions)))
        first, second = results
        assert core.written() == (["approval"] if approve_first else ["override"])
        assert first.outcome in (ApproveOutcome.APPROVED, RejectOutcome.CLOSED)
        assert second.outcome in (RejectOutcome.CASE_BUSY, ApproveOutcome.CASE_BUSY)
        assert core.leases == {}

    async def test_a_reject_that_did_not_know_of_the_approval_is_not_sent(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        reject = await a_reject(two)  # the dialog is open
        assert (await approve_once(one, *await an_approval(one))).outcome is ApproveOutcome.APPROVED
        result = await reject_once(two, *reject)
        assert result == RejectResult(RejectOutcome.CASE_CHANGED, why=Ineligible.ALREADY_APPROVED)
        assert core.written() == ["approval"]
        # Told of the approval, the operator may still reject.
        target, body = await a_reject(two)
        assert target.approved
        assert (await reject_once(two, target, body)).outcome is RejectOutcome.CLOSED
        assert core.written() == ["approval", "override"]

    async def test_an_approval_that_did_not_know_of_the_reject_is_not_sent(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        approval = await an_approval(one)
        assert (await reject_once(two, *await a_reject(two))).outcome is RejectOutcome.CLOSED
        result = await approve_once(one, *approval)
        assert result == ApproveResult(ApproveOutcome.CASE_CHANGED, why=Ineligible.CASE_NOT_OPEN)
        assert core.written() == ["override"]

    async def test_a_second_approval_reads_as_already_approved(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        second = await an_approval(two)
        await approve_once(one, *await an_approval(one))
        assert (await approve_once(two, *second)).outcome is ApproveOutcome.ALREADY_APPROVED
        assert writes(core) == [("1", "submit_verdict")]

    async def test_a_second_reject_is_not_sent(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        second = await a_reject(two)
        await reject_once(one, *await a_reject(one))
        assert (await reject_once(two, *second)).why is Ineligible.CASE_NOT_OPEN
        assert [bench for bench, _ in writes(core)] == ["1", "1"]

    @pytest.mark.parametrize("decision, decide, outcome", [
        (an_approval, approve_once, ApproveOutcome.CASE_CHANGED),
        (a_reject, reject_once, RejectOutcome.CASE_CHANGED),
    ])
    async def test_a_newer_proposal_is_not_decided_unseen(self, decision, decide, outcome):
        core = DecidingCore()
        bench = core.bench("1")
        shown = await decision(bench)
        core.rows.append(dict(produced("remediation_proposed", 5), id="vrd-newer"))
        result = await decide(bench, *shown)
        assert (result.outcome, result.why) == (outcome, Ineligible.NEW_PROPOSAL)
        assert writes(core) == []

    async def test_an_approval_of_an_older_proposal_is_not_one_of_this(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        await approve_once(one, *await an_approval(one))
        core.rows.append(dict(produced("remediation_proposed", 5), id="vrd-newer"))
        target, body = await a_reject(two)
        assert (target.remediation_id, target.approved) == ("vrd-newer", False)
        await approve_once(one, *await an_approval(one))
        assert (await reject_once(two, target, body)).why is Ineligible.ALREADY_APPROVED

    async def test_a_case_is_held_apart_from_the_others(self):
        core = DecidingCore()
        core.leases[lease_name("another-case")] = ("someone", 1000.0)
        bench = core.bench("1")
        assert (await approve_once(bench, *await an_approval(bench))).outcome is ApproveOutcome.APPROVED


# ------------------------------------------------------------------ #
# The lease                                                            #
# ------------------------------------------------------------------ #

class TestLease:
    async def test_it_covers_the_check_and_the_write(self):
        core = DecidingCore()
        bench = core.bench("1")
        reject = await a_reject(bench)
        core.calls.clear()
        await reject_once(bench, *reject)
        assert [method for _, method in core.calls] == [
            "acquire_named_lease", "get_case", "get_verdict", "get_descendants",
            "apply_override", "resolve_case", "release_named_lease"]

    async def test_a_bench_that_stopped_halfway_blocks_the_case_only_so_long(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        await one.acquire_named_lease(LEASE_NAME, decision_lease.HOLDER, decision_lease.LEASE_SECONDS)
        approval = await an_approval(two)
        assert (await approve_once(two, *approval)).outcome is ApproveOutcome.CASE_BUSY
        assert core.live_holder(LEASE_NAME).endswith("-1")  # not released by the one refused
        core.now += decision_lease.LEASE_SECONDS
        assert (await approve_once(two, *approval)).outcome is ApproveOutcome.APPROVED

    async def test_a_lease_this_bench_could_not_release_does_not_stop_its_retry(self):
        core = DecidingCore()
        bench = core.bench("1")
        await bench.acquire_named_lease(LEASE_NAME, decision_lease.HOLDER, decision_lease.LEASE_SECONDS)
        assert (await approve_once(bench, *await an_approval(bench))).outcome is ApproveOutcome.APPROVED

    def test_it_outlasts_the_check_and_the_write(self):
        """In the time common's client takes at worst, as BenchApp makes it."""
        client = CoreAPIClient()
        waits = sum(min(client.initial_backoff * 2**n, client.max_backoff)
                    for n in range(client.max_retries))
        # httpx gives connecting and reading the client's timeout each.
        attempt = 2 * client.timeout
        call = (client.max_retries + 1) * attempt + waits
        # The lease runs from when core granted it, at most one attempt before
        # the answer came.
        assert attempt + decision_lease.CHECK_SECONDS + call < decision_lease.LEASE_SECONDS

    def test_core_takes_the_name_and_the_holder(self):
        # nthlayer-core server.py: LEASE_NAME_MAX and LEASE_HOLDER_MAX, 256.
        assert len(decision_lease.HOLDER) <= 256
        # Core does not limit a case's id. Long ones are still told apart, by
        # either end.
        long = {lease_name(case) for case in (
            "a" + "c" * 300, "b" + "c" * 300, "c" * 300 + "a", "c" * 300 + "b")}
        assert len(long) == 4 and all(len(name) <= 256 for name in long)
        assert len(lease_name("c" * 241)) == 256 and len(lease_name("c" * 242)) <= 256
        assert lease_name("\ud800" * 300)
        assert 1 <= decision_lease.LEASE_SECONDS <= 3600  # LEASE_TTL_CAP

    def test_every_bench_holds_it_under_a_name_of_its_own(self):
        """Core renews a lease for its holder, so two that share a name share it."""
        show = "from nthlayer_bench.sre.decision_lease import HOLDER; print(HOLDER)"
        holders = {subprocess.run([sys.executable, "-c", show], capture_output=True, text=True,
                                  check=True, timeout=60).stdout for _ in range(2)}
        assert len(holders) == 2

    async def test_a_reject_with_only_the_resolve_left_needs_no_lease(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        target, body = await a_reject(one)
        await one.apply_override(target.remediation_id, body)
        await two.acquire_named_lease(LEASE_NAME, decision_lease.HOLDER, 300)
        result = await reject_once(one, replace(target, override_recorded=True), None)
        assert result.outcome is RejectOutcome.CLOSED

    async def test_a_reject_whose_answer_was_lost_is_replayed(self):
        """The override landed after the retry read the case: core knows the body."""
        core = DecidingCore()
        bench = core.bench("1")
        target, body = await a_reject(bench)
        await bench.apply_override(target.remediation_id, body)
        assert (await reject_once(bench, target, body)).outcome is RejectOutcome.CLOSED

    async def test_another_benchs_override_is_left_to_core(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        target, body = await a_reject(one)
        await two.apply_override(target.remediation_id, (await a_reject(two))[1])
        assert (await reject_once(one, target, body)).outcome is RejectOutcome.OVERRIDE_CONFLICT


# ------------------------------------------------------------------ #
# Core refuses, or does not answer                                     #
# ------------------------------------------------------------------ #

def answering(result) -> object:
    async def call(*args, **kwargs):
        if isinstance(result, Exception):
            raise result
        return result
    return call


DOWN = APIResult(ok=False, status_code=0, error="connection_failed")
HELD_UNTIL = datetime.fromisoformat(LEASE["held"].detail["expires_at"])


class TestCoreDoesNotGrantIt:
    @pytest.mark.parametrize("answer, approve, reject", [
        (DOWN, ApproveOutcome.LEASE_UNANSWERED, RejectOutcome.LEASE_UNANSWERED),
        (APIResult(ok=False, status_code=503, error="x"),
         ApproveOutcome.LEASE_UNANSWERED, RejectOutcome.LEASE_UNANSWERED),
        (httpx.ReadError("dropped"), ApproveOutcome.LEASE_UNANSWERED, RejectOutcome.LEASE_UNANSWERED),
        (LEASE["refused"], ApproveOutcome.REFUSED, RejectOutcome.REFUSED),
        (LEASE["held"], ApproveOutcome.CASE_BUSY, RejectOutcome.CASE_BUSY),
    ], ids=["down", "503", "dropped", "refused", "held"])
    async def test_nothing_is_sent(self, answer, approve, reject):
        core = DecidingCore()
        bench = core.bench("1")
        approval, rejection = await an_approval(bench), await a_reject(bench)
        bench.acquire_named_lease = answering(answer)
        core.calls.clear()
        approved, rejected = await approve_once(bench, *approval), await reject_once(bench, *rejection)
        assert (approved.outcome, rejected.outcome) == (approve, reject)
        # Released only where core may have granted it all the same.
        unanswered = approve is ApproveOutcome.LEASE_UNANSWERED
        assert core.calls == [("1", "release_named_lease")] * (2 if unanswered else 0)
        refused = answer is LEASE["refused"]
        assert (approved.core_reason is not None) is (rejected.core_reason is not None) is refused
        # Core's own words for when the lease in its answer ends.
        free_at = HELD_UNTIL if answer is LEASE["held"] else None
        assert approved.free_at == rejected.free_at == free_at

    @pytest.mark.parametrize("detail", [
        None, {}, {"expires_at": None}, {"expires_at": 1.5}, {"expires_at": "soon"}, "held", ["held"],
    ], ids=str)
    async def test_a_held_lease_without_a_readable_end_is_still_busy(self, detail):
        core = DecidingCore()
        bench = core.bench("1")
        approval = await an_approval(bench)
        bench.acquire_named_lease = answering(
            APIResult(ok=False, status_code=409, error="lease_held", detail=detail))
        assert await approve_once(bench, *approval) == ApproveResult(ApproveOutcome.CASE_BUSY)

    @pytest.mark.parametrize("answer, free_at, problem", [
        (DOWN, None, "0 connection_failed"),
        (APIResult(ok=False, status_code=503, error="busy\nnow"), None, "503 busy\\nnow"),
        (httpx.ReadError("dropped"), None, "ReadError"),
        (LEASE["refused"], None, None),
        (LEASE["held"], HELD_UNTIL.isoformat(), None),
    ], ids=["down", "503", "dropped", "refused", "held"])
    async def test_the_log_says_what_held_it_up(self, answer, free_at, problem, caplog):
        core = DecidingCore()
        bench = core.bench("1")
        approval = await an_approval(bench)
        bench.acquire_named_lease = answering(answer)
        with caplog.at_level(logging.WARNING, logger=decision_lease.__name__):
            await approve_once(bench, *approval)
        (logged,) = [r for r in caplog.records if r.name == decision_lease.__name__]
        assert logged.args[0] == CASE_ID
        assert logged.args[-2:] == (free_at, problem)

    @pytest.mark.parametrize("lost", [DOWN, httpx.ReadError("dropped")], ids=["timed-out", "dropped"])
    async def test_one_core_granted_without_an_answer_blocks_no_one(self, lost):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        approval, reject = await an_approval(one), await a_reject(two)
        take = one.acquire_named_lease

        async def answer_lost(*args):
            await take(*args)
            return await answering(lost)()

        one.acquire_named_lease = answer_lost
        assert (await approve_once(one, *approval)).outcome is ApproveOutcome.LEASE_UNANSWERED
        assert (await reject_once(two, *reject)).outcome is RejectOutcome.CLOSED

    @pytest.mark.parametrize("decision, decide", [(an_approval, approve_once), (a_reject, reject_once)])
    async def test_a_core_without_leases_still_takes_a_decision(self, decision, decide, caplog):
        core = DecidingCore()
        bench = core.bench("1")
        bench.acquire_named_lease = answering(LEASE["absent"])
        bench.release_named_lease = answering(LEASE["absent"])
        shown = await decision(bench)
        with caplog.at_level(logging.WARNING, logger=decision_lease.__name__):
            result = await decide(bench, *shown)
        assert result.outcome in (ApproveOutcome.APPROVED, RejectOutcome.CLOSED)
        (warned,) = caplog.records  # that it decided without one
        assert warned.args == (CASE_ID,)

    async def test_the_case_decided_without_one_is_logged_on_one_line(self, caplog):
        bench = DecidingCore().bench("1")
        bench.acquire_named_lease = bench.release_named_lease = answering(LEASE["absent"])
        with caplog.at_level(logging.WARNING, logger=decision_lease.__name__):
            assert await decide_once(bench, "case\nforged", write=answering("w"),
                                     changed=answering(None)) == "w"
        (warned,) = caplog.records
        assert warned.args == ("case\\nforged",)

    async def test_and_still_looks_at_the_case_again(self):
        core = DecidingCore()
        one, two = core.bench("1"), core.bench("2")
        reject = await a_reject(two)
        await approve_once(one, *await an_approval(one))
        two.acquire_named_lease = answering(LEASE["absent"])
        assert (await reject_once(two, *reject)).why is Ineligible.ALREADY_APPROVED


class TestTheCaseCannotBeRead:
    @pytest.mark.parametrize("answer", [
        DOWN, httpx.ReadError("dropped"), APIResult(ok=False, status_code=403, error="forbidden"),
    ], ids=["down", "dropped", "403"])
    @pytest.mark.parametrize("decision, decide, outcome", [
        (an_approval, approve_once, ApproveOutcome.CASE_UNREAD),
        (a_reject, reject_once, RejectOutcome.CASE_UNREAD),
    ])
    async def test_nothing_is_written_and_the_lease_is_given_up(self, answer, decision, decide, outcome):
        core = DecidingCore()
        bench = core.bench("1")
        shown = await decision(bench)
        bench.get_descendants = answering(answer)
        assert (await decide(bench, *shown)).outcome is outcome
        assert writes(core) == [] and core.leases == {}

    async def test_a_read_that_hangs_is_cut_off(self, monkeypatch):
        monkeypatch.setattr(decision_lease, "CHECK_SECONDS", 0.01)
        core = DecidingCore()
        bench = core.bench("1")
        approval = await an_approval(bench)
        bench.before["get_case"] = asyncio.Event()
        async with asyncio.timeout(10):
            result = await approve_once(bench, *approval)
        assert result.outcome is ApproveOutcome.CASE_UNREAD
        assert writes(core) == [] and core.leases == {}


class TestDecideOnce:
    async def _decide(self, bench, *, write, changed=None):
        async def unchanged():
            return None
        return await decide_once(bench, CASE_ID, changed=changed or unchanged, write=write)

    async def test_a_write_that_raises_gives_the_lease_up(self):
        core = DecidingCore()
        with pytest.raises(httpx.ReadError):
            await self._decide(core.bench("1"), write=answering(httpx.ReadError("dropped")))
        assert core.leases == {}

    async def test_a_bug_in_the_check_is_not_taken_for_an_outage(self):
        core = DecidingCore()
        with pytest.raises(KeyError):
            await self._decide(core.bench("1"), write=answering("w"), changed=answering(KeyError("x")))
        assert core.leases == {}

    @pytest.mark.parametrize("problem", [DOWN, RuntimeError("boom"), LEASE["release_held"]])
    async def test_a_lease_that_is_not_released_does_not_undo_the_decision(self, problem, caplog):
        bench = DecidingCore().bench("1")
        bench.release_named_lease = answering(problem)
        assert await self._decide(bench, write=answering("written")) == "written"
        assert len(caplog.records) == 1

    async def test_that_is_logged_on_one_line(self, caplog):
        bench = DecidingCore().bench("1")
        # What common's client makes of a proxy's page: its text, as it came.
        bench.release_named_lease = answering(
            APIResult(ok=False, status_code=502, error="<html>\nBad gateway"))

        async def unchanged():
            return None

        await decide_once(bench, "case\nforged", changed=unchanged, write=answering("w"))
        (record,) = caplog.records
        assert record.args == ("case\\nforged", "<html>\\nBad gateway")

    async def test_a_lease_already_gone_is_no_problem(self, caplog):
        bench = DecidingCore().bench("1")
        bench.release_named_lease = answering(LEASE["release_free"])
        assert await self._decide(bench, write=answering("written")) == "written"
        assert caplog.records == []

    def test_the_operator_waits_only_moments_for_a_release(self):
        assert decision_lease.RELEASE_SECONDS <= 10

    async def test_a_release_that_hangs_does_not_hold_up_the_result(self, monkeypatch):
        monkeypatch.setattr(decision_lease, "RELEASE_SECONDS", 0.01)
        bench = DecidingCore().bench("1")
        bench.before["release_named_lease"] = asyncio.Event()
        async with asyncio.timeout(10):
            assert await self._decide(bench, write=answering("written")) == "written"

    async def test_a_write_cut_off_gives_the_lease_up(self):
        core = DecidingCore()
        writing = asyncio.Event()

        async def write():
            writing.set()
            await asyncio.Event().wait()

        task = asyncio.create_task(self._decide(core.bench("1"), write=write))
        await writing.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert core.leases == {}

    async def test_what_was_not_sent_is_logged_on_one_line(self, caplog):
        bench = DecidingCore().bench("1")
        with caplog.at_level(logging.WARNING, logger=decision_lease.__name__):
            result = await decide_once(bench, "case\nforged", write=answering("w"),
                                       changed=answering(Ineligible.NOT_PENDING))
        assert result == NotSent(NotSentReason.CHANGED, why=Ineligible.NOT_PENDING)
        (record,) = caplog.records
        assert record.args == ("case\\nforged", "changed", "not_pending", None, None, None)

    async def test_the_lease_lasts_as_long_as_it_says(self):
        core = DecidingCore()

        async def write():
            return dict(core.leases)

        assert [until for _, until in (await self._decide(core.bench("1"), write=write)).values()] == [
            decision_lease.LEASE_SECONDS]

    async def test_an_unreachable_core_during_the_check(self):
        result = await self._decide(DecidingCore().bench("1"), write=answering("w"),
                                    changed=answering(CoreUnreachableError({})))
        assert result == NotSent(NotSentReason.UNREAD)


@pytest.mark.parametrize("message, result, outcome", [
    (approve_message, ApproveResult, ApproveOutcome.CASE_CHANGED),
    (reject_message, RejectResult, RejectOutcome.CASE_CHANGED),
], ids=["approve", "reject"])
def test_the_operator_is_told_what_changed(message, result, outcome):
    severity, plain = message(result(outcome))
    told = {message(result(outcome, why=why)) for why in Ineligible}
    assert len(told) == len(Ineligible)  # each says something of its own
    assert all(said[0] == severity and said[1].startswith(plain) for said in told)


@pytest.mark.parametrize("message, result, outcome", [
    (approve_message, ApproveResult, ApproveOutcome),
    (reject_message, RejectResult, RejectOutcome),
], ids=["approve", "reject"])
def test_what_was_not_sent_is_never_shown_as_done(message, result, outcome):
    shown = {o.value: message(result(o))[0]
             for o in (outcome.CASE_BUSY, outcome.CASE_CHANGED, outcome.CASE_UNREAD,
                       outcome.LEASE_UNANSWERED)}
    assert shown == {"case_busy": "warning", "case_changed": "warning", "case_unread": "error",
                     "lease_unanswered": "error"}


@pytest.mark.parametrize("message, result, outcome", [
    (approve_message, ApproveResult, ApproveOutcome),
    (reject_message, RejectResult, RejectOutcome),
], ids=["approve", "reject"])
def test_only_what_was_not_sent_is_said_not_to_be(message, result, outcome):
    """An unconfirmed write may have landed: it must not claim otherwise."""
    said = {o: message(result(o))[1] for o in outcome}
    assert {o for o, text in said.items() if re.search("nothing was sent|yours was not sent", text)} == {
        outcome.CASE_BUSY, outcome.CASE_CHANGED, outcome.CASE_UNREAD, outcome.LEASE_UNANSWERED}
    # An earlier try may have been.
    assert "nothing was sent this time" in said[outcome.LEASE_UNANSWERED]


@pytest.mark.parametrize("message, result, outcome, retryable, key", [
    (approve_message, ApproveResult, ApproveOutcome, remediation_approve.RETRYABLE, "a"),
    (reject_message, RejectResult, RejectOutcome, remediation_reject.RETRYABLE, "x"),
], ids=["approve", "reject"])
def test_the_key_to_press_again_is_the_one_that_was_pressed(message, result, outcome, retryable, key):
    """The other key decides the opposite."""
    assert {o: re.findall(r"Press (\w+)", message(result(o))[1]) for o in outcome} == {
        o: [key] if o in retryable else [] for o in outcome}


@pytest.fixture
def far_from_utc(monkeypatch):
    with monkeypatch.context() as patched:
        patched.setenv("TZ", "Asia/Tokyo")
        time.tzset()
        yield
    time.tzset()


@pytest.mark.usefixtures("far_from_utc")
@pytest.mark.parametrize("message, result, outcome", [
    (approve_message, ApproveResult, ApproveOutcome),
    (reject_message, RejectResult, RejectOutcome),
], ids=["approve", "reject"])
def test_the_operator_is_told_when_the_case_is_free_again(message, result, outcome):
    plain = message(result(outcome.CASE_BUSY))
    at = datetime(2026, 12, 31, 1, 2, 3, 4, tzinfo=timezone.utc)
    severity, text = message(result(outcome.CASE_BUSY, free_at=at))
    assert severity == plain[0] and text.startswith(plain[1])
    assert re.findall(r"\d+", text) == ["01", "02", "03"]
    # Else it reads as the wait for a Bench that is about to be done, or as
    # this machine's time.
    assert "stopped" in text and "core's clock" in text


@pytest.mark.usefixtures("far_from_utc")
@pytest.mark.parametrize("stamp", ["2026-12-31T01:02:03+00:00", "2026-12-31T03:02:03+02:00"])
def test_the_end_of_the_others_lease_is_read_in_utc(stamp):
    """Whatever zone core's stamp is in."""
    answer = APIResult(ok=False, status_code=409, error="lease_held", detail={"expires_at": stamp})
    assert "01:02:03 UTC" in decision_lease.when_free(
        decision_lease._not_granted(answer, "case-1").free_at)
