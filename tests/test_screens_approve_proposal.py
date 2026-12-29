"""Tests for the approve-proposal flow on CaseDetailScreen (opensrm-bjay).

Fixture provenance: ``tests/remediation_fixtures.py`` and, for respond's
reading of the approval written, ``tests/respond_read.py`` (see
``test_sre_remediation_approve.py``). Core's ``POST /verdicts`` answers are
nthlayer-core server.py ``post_verdict``'s. Assertions are on structured
state (the screen stack, client calls and their arguments,
``last_approve_outcome``), never on rendered text.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from nthlayer_common.api_client import APIResult, CoreAPIClient
from core_auth import WHOAMI
from deciding_core import LEASE
from remediation_fixtures import CASE_ID, a_case, chain, produced
from respond_read import Decision, read_decision
from textual.app import App, ComposeResult
from textual.widgets import Static

from nthlayer_bench.screens.approve_proposal import ApproveProposalScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.reject_proposal import RejectProposalScreen
from nthlayer_bench.sre.brief import PagingBrief
from nthlayer_bench.sre.operator_identity import OperatorIdentity, operator_identity
from nthlayer_bench.sre.remediation_approve import ApproveOutcome
from nthlayer_bench.sre.remediation_reject import RejectOutcome

OK_SUBMIT = APIResult(ok=True, status_code=201, data={"id": "x"})
UNREACHABLE = APIResult(ok=False, status_code=0, error="connection_failed")
OK_OVERRIDE = APIResult(ok=True, status_code=200, data={"status": "overridden"})
OK_RESOLVE = APIResult(ok=True, status_code=200, data={"resolved": True})

# Who the operator says they are: core records the hash.
ALICE = operator_identity("alice")


class _Harness(App):
    def __init__(self, screen: CaseDetailScreen) -> None:
        super().__init__()
        self._screen = screen

    def compose(self) -> ComposeResult:
        return iter([])

    def on_mount(self) -> None:
        self.push_screen(self._screen)


def _rows() -> list[dict]:
    return chain(produced("triage", 1), produced("remediation_proposed", 2))


def _client(rows: list[dict], *, submit: list[APIResult] | None = None) -> AsyncMock:
    client = AsyncMock(spec=CoreAPIClient)
    client.whoami.return_value = WHOAMI["open"]
    client.acquire_named_lease.return_value = LEASE["granted"]
    client.release_named_lease.return_value = LEASE["released"]
    client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case())
    client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=rows[0])
    client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=rows[1:])
    client.submit_verdict.side_effect = submit or [OK_SUBMIT]
    client.apply_override.side_effect = [OK_OVERRIDE]
    client.resolve_case.side_effect = [OK_RESOLVE]
    return client


def _brief() -> PagingBrief:
    return PagingBrief(case_id=CASE_ID, service="payment-api", severity=2,
                       summary="breach", state="remediation_proposed")


async def _run(client, steps, *, named: OperatorIdentity | None = ALICE):
    screen = CaseDetailScreen(client, CASE_ID)
    app = _Harness(screen)
    if named is not None:
        app.named_operator = named  # as BenchApp holds it
    with patch("nthlayer_bench.widgets.case_brief.build_paging_brief",
               new=AsyncMock(return_value=_brief())):
        async with app.run_test() as pilot:
            await pilot.pause()
            await steps(app, screen, pilot)
    return screen


async def _confirm(pilot, reason: str, key: str = "a") -> None:
    await pilot.press(key)
    await pilot.pause()
    for ch in reason:
        await pilot.press(ch)
    await pilot.press("enter")
    await pilot.pause()
    await pilot.pause()


async def _settle(pilot, n: int = 5) -> None:
    for _ in range(n):
        await pilot.pause()


@pytest.mark.asyncio
async def test_confirm_writes_the_approval_respond_reads():
    rows = _rows()
    rem = rows[-1]
    client = _client(rows)

    async def steps(app, screen, pilot):
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ApproveProposalScreen)
        assert app.screen.query_one("#approve-proposal", Static)._render_markup is False
        for ch in "ok":
            await pilot.press(ch)
        await pilot.press("enter")
        await _settle(pilot)
        assert app.screen is screen

    screen = await _run(client, steps)
    assert screen.last_approve_outcome is ApproveOutcome.APPROVED
    ((verdict,), _) = client.submit_verdict.await_args
    assert verdict["judgment"]["reasoning"] == "ok"
    assert verdict["metadata"]["custom"]["reviewer"] == ALICE.recorded
    read = chain(rem, verdict)
    assert read_decision(rem["id"], read[1], read[2:]).decision is Decision.APPROVE
    # Approving neither overrides nor closes the case.
    client.apply_override.assert_not_awaited()
    client.resolve_case.assert_not_awaited()


@pytest.mark.asyncio
async def test_escape_writes_nothing():
    client = _client(_rows())

    async def steps(app, screen, pilot):
        await pilot.press("a")
        await pilot.pause()
        assert isinstance(app.screen, ApproveProposalScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is screen

    screen = await _run(client, steps)
    client.submit_verdict.assert_not_awaited()
    assert screen.last_approve_outcome is None


@pytest.mark.asyncio
async def test_already_approved_opens_no_dialog():
    rows = _rows()
    client = _client(rows)

    async def steps(app, screen, pilot):
        await _confirm(pilot, "")
        assert screen.last_approve_outcome is ApproveOutcome.APPROVED
        # Core now holds the approval: the next read sees it.
        ((verdict,), _) = client.submit_verdict.await_args
        client.get_descendants.return_value = APIResult(
            ok=True, status_code=200, data=chain(rows[-1], verdict)[1:])
        await pilot.press("a")
        await _settle(pilot)
        assert app.screen is screen

    await _run(client, steps)
    assert client.submit_verdict.await_count == 1


@pytest.mark.asyncio
async def test_retry_replays_the_same_verdict():
    client = _client(_rows(), submit=[UNREACHABLE, OK_SUBMIT])

    async def steps(app, screen, pilot):
        await _confirm(pilot, "ok")
        assert screen.last_approve_outcome is ApproveOutcome.UNREACHABLE
        assert screen.has_pending_approval
        await pilot.press("a")
        await _settle(pilot)
        # The retry needs no second confirmation.
        assert app.screen is screen

    screen = await _run(client, steps)
    assert screen.last_approve_outcome is ApproveOutcome.APPROVED
    assert not screen.has_pending_approval
    sent = [call.args[0] for call in client.submit_verdict.await_args_list]
    assert len(sent) == 2 and sent[0] == sent[1]


@pytest.mark.asyncio
async def test_lost_answer_retry_meets_409_and_reads_approved():
    duplicate = APIResult(ok=False, status_code=409, error="duplicate", detail={"id": "x"})
    client = _client(_rows(), submit=[UNREACHABLE, duplicate])

    async def steps(app, screen, pilot):
        await _confirm(pilot, "")
        await pilot.press("a")
        await _settle(pilot)

    screen = await _run(client, steps)
    assert screen.last_approve_outcome is ApproveOutcome.ALREADY_APPROVED
    assert not screen.has_pending_approval


@pytest.mark.asyncio
async def test_stored_retry_dropped_once_rejected():
    rows = _rows()
    client = _client(rows, submit=[UNREACHABLE])

    async def steps(app, screen, pilot):
        await _confirm(pilot, "")
        assert screen.has_pending_approval
        client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case("resolved"))
        await pilot.press("a")
        await _settle(pilot)
        assert app.screen is screen
        assert not screen.has_pending_approval

    await _run(client, steps)
    assert client.submit_verdict.await_count == 1


@pytest.mark.asyncio
async def test_approve_blocks_a_reject_while_writing():
    """One decision per case at a time: x during a slow approval write
    opens no reject dialog and sends no override."""
    client = _client(_rows())
    release = asyncio.Event()

    async def slow_submit(verdict):
        await release.wait()
        return OK_SUBMIT

    async def steps(app, screen, pilot):
        client.submit_verdict.side_effect = slow_submit
        await _confirm(pilot, "")
        await pilot.press("x")
        await _settle(pilot)
        assert app.screen is screen
        release.set()
        await _settle(pilot)
        # Free again once the approval is written.
        await pilot.press("x")
        await _settle(pilot, 2)
        assert isinstance(app.screen, RejectProposalScreen)

    screen = await _run(client, steps)
    assert screen.last_approve_outcome is ApproveOutcome.APPROVED
    client.apply_override.assert_not_awaited()


@pytest.mark.asyncio
async def test_reject_blocks_an_approve_while_writing():
    client = _client(_rows())
    release = asyncio.Event()

    async def slow_override(verdict_id, body):
        await release.wait()
        return OK_OVERRIDE

    async def steps(app, screen, pilot):
        client.apply_override.side_effect = slow_override
        await _confirm(pilot, "", key="x")
        await pilot.press("a")
        await _settle(pilot)
        assert app.screen is screen
        release.set()
        await _settle(pilot)

    screen = await _run(client, steps)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    client.submit_verdict.assert_not_awaited()


@pytest.mark.asyncio
async def test_leaving_the_screen_does_not_cut_an_approval_off():
    client = _client(_rows())
    release = asyncio.Event()

    async def slow_submit(verdict):
        await release.wait()
        return OK_SUBMIT

    async def steps(app, screen, pilot):
        client.submit_verdict.side_effect = slow_submit
        await _confirm(pilot, "")
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is not screen
        release.set()
        await _settle(pilot)

    screen = await _run(client, steps)
    assert screen.last_approve_outcome is ApproveOutcome.APPROVED


@pytest.mark.asyncio
async def test_leaving_mid_read_frees_the_case():
    client = _client(_rows())
    answer = asyncio.Event()
    original = client.get_case.return_value

    async def slow_get_case(case_id):
        await answer.wait()
        return original

    async def steps(app, screen, pilot):
        client.get_case.side_effect = slow_get_case
        await pilot.press("a")
        await pilot.pause()
        await pilot.press("escape")
        await pilot.pause()
        client.get_case.side_effect = None
        reopened = CaseDetailScreen(client, CASE_ID)
        app.push_screen(reopened)
        await pilot.pause()
        await pilot.press("a")
        await _settle(pilot, 2)
        assert isinstance(app.screen, ApproveProposalScreen)

    await _run(client, steps)
