"""x and a when another Bench decides on the same case (opensrm-o6c5), and when
several keys arrive at once (opensrm-fwpka, opensrm-px6si).

Core is ``deciding_core.DecidingCore``. The operator under test has the case
open; the other one decides through the same functions, as a client of the
same core. Assertions are on the screen stack, the outcomes and what core
holds, never on rendered text.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from deciding_core import LEASE_NAME, DecidingCore, a_reject, an_approval
from remediation_fixtures import CASE_ID
from terminal_keys import at_once
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Static

from nthlayer_bench.screens.approve_proposal import ApproveProposalScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.reject_proposal import (
    EFFECT,
    EFFECT_ON_APPROVED,
    RejectProposalScreen,
)
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.operator_identity import operator_identity
from nthlayer_bench.sre.remediation_approve import ApproveOutcome, approve_once
from nthlayer_bench.sre.remediation_reject import RejectOutcome, reject_once


async def settle(pilot) -> None:
    for _ in range(12):  # each call to core is a turn of the loop
        await pilot.pause()


@pytest.fixture
async def bench():
    """(core, screen, press): an operator with the case open."""
    core = DecidingCore()
    screen = CaseDetailScreen(core.bench("mine"), CASE_ID)
    app = App()
    app.named_operator = operator_identity("alice")
    down = AsyncMock(side_effect=CoreUnreachableError({}))
    with patch("nthlayer_bench.widgets.case_brief.build_paging_brief", down):
        async with app.run_test() as pilot:
            async def press(*keys: str) -> None:
                for key in keys:
                    await pilot.press(key)
                    await settle(pilot)

            await app.push_screen(screen)
            await settle(pilot)
            yield core, screen, press


async def test_a_reject_shown_no_approval_is_offered_again_with_it(bench):
    core, screen, press = bench
    theirs = core.bench("theirs")
    await press("x")
    dialog = screen.app.screen
    assert isinstance(dialog, RejectProposalScreen) and not dialog._target.approved
    assert str(dialog.query_one("#reject-effect", Static).content) == EFFECT
    await approve_once(theirs, *await an_approval(theirs))
    await press("enter")
    assert screen.last_reject_outcome is RejectOutcome.CASE_CHANGED
    assert core.written() == ["approval"]
    assert not screen.has_pending_reject
    # Pressed again: a new dialog, which says the proposal is approved.
    await press("x")
    dialog = screen.app.screen
    assert isinstance(dialog, RejectProposalScreen) and dialog._target.approved
    assert str(dialog.query_one("#reject-effect", Static).content) == EFFECT_ON_APPROVED
    await press("enter")
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    assert core.written() == ["approval", "override"]


async def test_an_approval_after_their_reject_is_not_sent(bench):
    core, screen, press = bench
    theirs = core.bench("theirs")
    await press("a")
    assert isinstance(screen.app.screen, ApproveProposalScreen)
    await reject_once(theirs, *await a_reject(theirs))
    await press("enter")
    assert screen.last_approve_outcome is ApproveOutcome.CASE_CHANGED
    assert core.written() == ["override"]


@pytest.mark.parametrize("key, busy, done, written", [
    ("a", ApproveOutcome.CASE_BUSY, ApproveOutcome.APPROVED, "approval"),
    ("x", RejectOutcome.CASE_BUSY, RejectOutcome.CLOSED, "override"),
])
async def test_a_decision_the_other_bench_held_up_is_sent_on_the_next_press(
        bench, key, busy, done, written):
    core, screen, press = bench
    await press(key)
    core.leases[LEASE_NAME] = ("theirs", core.now + 300)
    await press("o", "k", "enter")
    assert (screen.last_approve_outcome or screen.last_reject_outcome) is busy
    assert core.written() == []
    del core.leases[LEASE_NAME]
    await press(key)
    # No second dialog: the operator already gave the reason.
    assert screen.app.screen is screen
    assert (screen.last_approve_outcome or screen.last_reject_outcome) is done
    assert core.written() == [written]
    decision = core.rows[-1]
    reason = (decision["judgment"]["reasoning"] if key == "a"
              else decision["outcome"]["override"]["reasoning"])
    assert reason == "ok"


@pytest.mark.parametrize("key, written", [("a", "approval"), ("x", "override")])
async def test_a_key_that_comes_with_enter_is_not_in_the_reason(bench, key, written):
    core, screen, press = bench
    await press(key)
    at_once(screen.app, "o", "k", "j", "backspace", "enter", "x")
    await settle(Pilot(screen.app))
    assert core.written() == [written]
    decision = core.rows[-1]
    assert (decision["judgment"]["reasoning"] if key == "a"
            else decision["outcome"]["override"]["reasoning"]) == "ok"
    assert screen.app.screen is screen  # nor does it press x on the case


@pytest.mark.parametrize("after", ["enter", "x"])
@pytest.mark.parametrize("key", ["a", "x"])
async def test_what_comes_with_the_escape_that_cancels_does_nothing(bench, key, after):
    """The x is typed into the dialog, though that is closed by then."""
    core, screen, press = bench
    await press(key)
    at_once(screen.app, "o", "k", "escape", after)
    await settle(Pilot(screen.app))
    assert core.written() == []
    assert screen.app.screen is screen


@pytest.mark.parametrize(("keys", "decided", "left"), [
    (["enter", "enter"], True, False),
    (["o", "k", "enter", "enter", "enter"], True, False),
    (["enter", "escape"], True, True),
    (["escape", "enter"], False, False),
    (["escape", "escape"], False, True),
], ids=str)
@pytest.mark.parametrize(("key", "written"), [("a", "approval"), ("x", "override")])
@pytest.mark.parametrize("together", [False, True], ids=["one-by-one", "at-once"])
async def test_keys_after_the_one_that_closes_the_dialog_act_on_the_case(
        bench, together, key, written, keys, decided, left):
    """Escape leaves it, Enter does nothing there [opensrm-px6si]."""
    core, screen, press = bench
    await press(key)
    home, case, _dialog = screen.app.screen_stack
    if together:
        at_once(screen.app, *keys)
        await settle(Pilot(screen.app))
    else:
        await press(*keys)
    assert core.written() == ([written] if decided else [])
    assert screen.app.screen_stack == ([home] if left else [home, case])


async def test_a_reject_held_up_by_an_approval_is_not_replayed_over_it(bench):
    core, screen, press = bench
    theirs = core.bench("theirs")
    await press("x")
    core.leases[LEASE_NAME] = ("theirs", core.now + 300)
    await press("enter")
    assert screen.last_reject_outcome is RejectOutcome.CASE_BUSY
    del core.leases[LEASE_NAME]
    await approve_once(theirs, *await an_approval(theirs))
    await press("x")
    assert screen.last_reject_outcome is RejectOutcome.CASE_CHANGED
    assert core.written() == ["approval"] and not screen.has_pending_reject


async def test_a_dialog_left_open_holds_no_one_up(bench):
    core, screen, press = bench
    theirs = core.bench("theirs")
    await press("x")
    assert core.leases == {}
    assert (await approve_once(theirs, *await an_approval(theirs))).outcome is ApproveOutcome.APPROVED
