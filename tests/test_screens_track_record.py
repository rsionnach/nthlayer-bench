"""Tests for ``TrackRecordScreen`` and the way to it and from it."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest
from textual.widgets import Static
from track_record_fixtures import Core, ago, ok, proposal, rejection

from nthlayer_bench.app import BenchApp, ConnectionStatus
from nthlayer_bench.screens.case_bench import CaseBenchScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.situation_board import SituationBoardScreen
from nthlayer_bench.screens.track_record import TrackRecordScreen
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.widgets.track_record import TrackRecordPanel

FIND = "nthlayer_bench.screens.track_record.find_case_id"
CASE = {"id": "case-INC-2026-0001", "kind": "incident", "priority": "P2", "state": "resolved",
        "created_at": ago(hours=1).isoformat(), "underlying_verdict": "p", "service": "payment-api"}


def _app() -> BenchApp:
    """The Bench over a core with two rejected proposals, ``p`` the last rejected."""
    now = datetime.now(timezone.utc)
    core = Core(proposal("p", made=now - timedelta(hours=1)),
                rejection("p", at=now - timedelta(minutes=5)),
                proposal("q", made=now - timedelta(hours=2)),
                rejection("q", at=now - timedelta(minutes=9)), cases=(CASE,))
    core.get_verdict = AsyncMock(return_value=ok(core.rows[0]))
    core.get_descendants = AsyncMock(return_value=ok([]))
    core.get_assessments = AsyncMock(return_value=ok([]))
    core.aclose = AsyncMock()
    app = BenchApp()
    app._client = core
    return app


@pytest.fixture(autouse=True)
def _no_health_check():
    with patch.object(ConnectionStatus, "_check_health", AsyncMock()):
        yield


async def _open(pilot) -> None:
    await pilot.pause()
    await pilot.press("t")
    await pilot.pause()
    await pilot.pause()


async def test_t_opens_the_track_record_over_the_queue():
    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        assert isinstance(app.screen, TrackRecordScreen)
        assert len(app.screen.query(TrackRecordPanel)) == 1


@pytest.mark.parametrize("key", ["escape", "q"])
async def test_escape_and_q_go_back_to_the_queue(key):
    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        await pilot.press(key)
        await pilot.pause()
        assert isinstance(app.screen, CaseBenchScreen)


async def test_r_changes_the_range():
    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch.object(TrackRecordPanel, "next_range") as next_range:
            await pilot.press("r")
        next_range.assert_called_once_with()


async def test_enter_opens_the_rejected_proposal_s_case():
    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, CaseDetailScreen)
        assert app.screen.case_id == "case-INC-2026-0001"


@pytest.mark.parametrize(("lookup", "severity", "logged"), [
    (AsyncMock(return_value=None), "warning", False),
    (AsyncMock(side_effect=CoreUnreachableError({"error": "x"})), "error", False),
    (AsyncMock(side_effect=RuntimeError("bug")), "error", True),
])
async def test_a_case_that_cannot_be_opened_is_a_toast_and_the_screen_stays(
        lookup, severity, logged, caplog):
    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch(FIND, new=lookup), patch.object(app, "notify") as notify:
            await pilot.press("enter")
            await pilot.pause()
            await pilot.pause()
        assert isinstance(app.screen, TrackRecordScreen)
        assert [call.kwargs["severity"] for call in notify.call_args_list] == [severity]
        assert any(r.exc_info for r in caplog.records) is logged


async def test_a_lookup_says_so_and_a_repeated_enter_does_not_restart_it():
    release = asyncio.Event()
    asked = []

    async def lookup(_client, proposal):
        asked.append(proposal.verdict_id)
        await release.wait()

    def status() -> str:
        return str(app.screen.query_one("#status", Static).content)

    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch(FIND, new=lookup):
            await pilot.press("enter", "enter")
            assert (asked, bool(status())) == (["p"], True)
            release.set()
            await pilot.pause()
            await pilot.pause()
            assert status() == ""
            await pilot.press("enter")  # over: it can be asked again
            assert asked == ["p", "p"]


async def test_the_last_proposal_entered_is_the_one_opened():
    release = asyncio.Event()

    async def lookup(_client, proposal):
        await release.wait()
        return f"case-{proposal.verdict_id}"

    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch(FIND, new=lookup):
            await pilot.press("enter", "down", "enter")
            await pilot.pause()
            assert str(app.screen.query_one("#status", Static).content)  # still looking
            release.set()
            await pilot.pause()
            await pilot.pause()
        assert [type(s) for s in app.screen_stack[-2:]] == [TrackRecordScreen, CaseDetailScreen]
        assert app.screen.case_id == "case-q"


async def test_a_lookup_that_ends_under_another_screen_opens_nothing():
    release = asyncio.Event()

    async def lookup(_client, _proposal):
        await release.wait()
        return "case-1"

    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch(FIND, new=lookup):
            await pilot.press("enter")
            await app.push_screen(SituationBoardScreen(app._client))
            release.set()
            await pilot.pause()
            await pilot.pause()
        assert isinstance(app.screen, SituationBoardScreen)


async def test_a_lookup_that_ends_after_the_operator_left_opens_nothing():
    release = asyncio.Event()

    async def lookup(_client, _proposal):
        await release.wait()
        return "case-1"

    app = _app()
    async with app.run_test() as pilot:
        await _open(pilot)
        with patch(FIND, new=lookup):
            await pilot.press("enter")
            await pilot.press("escape")
            release.set()
            await pilot.pause()
            await pilot.pause()
        assert isinstance(app.screen, CaseBenchScreen)
