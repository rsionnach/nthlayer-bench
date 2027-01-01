"""Quitting while a decision is on its way to core (opensrm-5b6eg).

Core is ``deciding_core.DecidingCore``, which can hold any one call. Every quit
is a key pressed in the running app; assertions are on what core holds and on
whether the Bench is still open, never on rendered text.
"""
from __future__ import annotations

import asyncio
from contextlib import contextmanager, nullcontext
from unittest.mock import AsyncMock, patch

import pytest
from deciding_core import LEASE_NAME, DecidingCore
from nthlayer_common.api_client import APIResult
from remediation_fixtures import CASE_ID, produced
from terminal_keys import at_once
from textual.screen import ModalScreen

from nthlayer_bench.app import QUIT_REPEAT_SECONDS, BenchApp
from nthlayer_bench.quitting import decisions_being_sent
from nthlayer_bench.screens.case_bench import CaseBenchScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen, _decisions_in_flight
from nthlayer_bench.screens.case_review import CaseReviewScreen
from nthlayer_bench.sre import remediation_approve, remediation_reject
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.case_bench import CaseBenchView
from nthlayer_bench.sre.operator_identity import operator_identity
from nthlayer_bench.sre.remediation_approve import ApproveOutcome
from nthlayer_bench.sre.remediation_reject import RejectOutcome

DECISIONS = pytest.mark.parametrize("key", ["a", "x"], ids=["approve", "reject"])
# On the case, and leaving it first.
QUITS = pytest.mark.parametrize(
    "quit_keys", [["ctrl+q"], ["escape", "q"], ["q", "q"]], ids=str)
# The write that ends each.
LAST_WRITE = {"a": "submit_verdict", "x": "resolve_case"}


async def until(condition) -> None:
    async with asyncio.timeout(10):
        while not condition():
            await asyncio.sleep(0.005)


class Bench:
    """A BenchApp with the case open, and the core it decides through."""

    def __init__(self, app: BenchApp, core: DecidingCore, client) -> None:
        self.app, self.core, self.client = app, core, client

    @property
    def quit(self) -> bool:
        return self.app._exit

    def hold(self, method: str) -> asyncio.Event:
        self.client.before[method] = asyncio.Event()
        return self.client.before[method]

    async def ask(self, key: str) -> None:
        """Open the dialog."""
        self.press(key)
        await until(lambda: len(self.app.screen_stack) == 4)

    def press(self, *keys: str) -> None:
        at_once(self.app, *keys)

    async def reached(self, method: str, times: int = 1) -> None:
        await until(lambda: self.calls(method) >= times)

    def calls(self, method: str) -> int:
        return self.client.asked.count(method)

    async def stays_open(self, seconds: float = 0.15) -> None:
        await asyncio.sleep(seconds)
        assert not self.quit

    @contextmanager
    def core_unreachable(self):
        """For the write that makes the decision."""
        with patch.object(self.client, "submit_verdict", _unreachable), \
                patch.object(self.client, "apply_override", _unreachable):
            yield

    def toasts(self, severity: str) -> int:
        return sum(toast.severity == severity for toast in self.app._notifications)

    def decided(self, key: str) -> bool:
        """Core has all of it: a reject also closes the case, and no one else
        is kept from deciding."""
        if LEASE_NAME in self.core.leases:
            return False
        if key == "a":
            return self.core.written() == ["approval"]
        return self.core.written() == ["override"] and self.core.case["state"] == "resolved"


def _bench_client(core: DecidingCore):
    client = core.bench("mine")
    client.asked = []
    call = client._call

    async def _call(method: str) -> None:
        client.asked.append(method)
        await call(method)

    client._call = _call
    client.whoami_fails = False
    whoami = client.whoami

    async def _whoami() -> APIResult:
        answer = await whoami()
        return await _unreachable() if client.whoami_fails else answer

    client.whoami = _whoami
    client.closed = False

    async def close() -> None:
        client.closed = True

    client.close = close
    return client


@pytest.fixture
async def bench(monkeypatch):
    monkeypatch.setattr("nthlayer_bench.app.QUIT_REPEAT_SECONDS", 0.1)  # 0.7
    core = DecidingCore()
    client = _bench_client(core)
    app = BenchApp("http://core.invalid", initial_case_id=CASE_ID,
                   identity=operator_identity("alice"))
    app._client = client
    down = AsyncMock(side_effect=CoreUnreachableError({}))
    with (
        patch("nthlayer_bench.widgets.case_brief.build_paging_brief", down),
        patch("nthlayer_bench.widgets.case_bench.fetch_case_bench",
              AsyncMock(return_value=CaseBenchView())),
        patch("nthlayer_bench.app.ConnectionStatus._check_health", AsyncMock()),
    ):
        async with app.run_test() as pilot:
            await until(lambda: isinstance(app.screen, CaseDetailScreen))
            await pilot.pause()
            yield Bench(app, core, client)


@DECISIONS
@pytest.mark.parametrize("keys", [
    ["enter", "ctrl+q"],
    ["o", "k", "enter", "ctrl+q"],
    ["enter", "ctrl+q", "ctrl+q", "ctrl+q"],
    ["enter", "escape", "ctrl+q"],
], ids=str)
async def test_a_quit_in_the_same_read_as_the_decision_comes_after_it(bench, key, keys):
    await bench.ask(key)
    bench.press(*keys)
    await until(lambda: bench.quit)
    assert bench.decided(key)


@DECISIONS
@QUITS
@pytest.mark.parametrize("held", ["acquire_named_lease", "last write", "release_named_lease"])
async def test_a_quit_waits_for_a_decision_being_sent(bench, key, quit_keys, held):
    if held == "last write":
        held = LAST_WRITE[key]
    answer = bench.hold(held)
    await bench.ask(key)
    bench.press("enter")
    await bench.reached(held)
    bench.press(*quit_keys)
    await bench.stays_open()
    assert not bench.client.closed
    answer.set()
    await until(lambda: bench.quit)
    assert bench.decided(key)


@DECISIONS
async def test_the_bench_stays_open_when_the_decision_did_not_reach_core(bench, key):
    """The retry is in memory: a Bench that quit would lose it."""
    answer = bench.hold("acquire_named_lease")
    await bench.ask(key)
    bench.press("enter", "ctrl+q")
    await bench.reached("acquire_named_lease")
    with bench.core_unreachable():
        answer.set()
        await until(lambda: not _sending(bench))
        await bench.stays_open()
    screen = bench.app.screen
    assert screen.has_pending_approval or screen.has_pending_reject
    # The outcome, and that the Bench is open because of it.
    assert bench.toasts("error") + bench.toasts("warning") == 2
    # The same decision, tried again, and a quit that comes with the key.
    bench.press(key, "ctrl+q")
    await until(lambda: bench.quit)
    assert bench.decided(key)


@DECISIONS
async def test_the_bench_stays_open_when_someone_else_is_deciding(bench, key):
    await bench.ask(key)
    bench.core.leases[LEASE_NAME] = ("theirs", bench.core.now + 300)
    bench.press("enter", "ctrl+q")
    await until(lambda: bench.toasts("warning") == 2)
    await bench.stays_open()
    assert bench.core.written() == []


@DECISIONS
async def test_a_quit_given_up_says_no_more_that_it_waits(bench, monkeypatch, key):
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.5)
    await bench.ask(key)
    bench.core.leases[LEASE_NAME] = ("theirs", bench.core.now + 300)
    bench.press("enter", "ctrl+q")
    await until(lambda: bench.toasts("warning") == 2)
    await bench.stays_open(0.7)
    assert bench.toasts("warning") == 2


@DECISIONS
async def test_a_quit_after_that_leaves_without_the_decision(bench, key):
    await bench.ask(key)
    with bench.core_unreachable():
        bench.press("enter", "ctrl+q")
        await until(lambda: bench.toasts("error") + bench.toasts("warning") == 2)
    await bench.stays_open()
    bench.press("ctrl+q")
    await until(lambda: bench.quit)
    assert bench.core.written() == []


@DECISIONS
async def test_a_second_quit_leaves_at_once_when_told_what_it_cuts_off(
        bench, monkeypatch, caplog, key):
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.3)
    bench.hold("acquire_named_lease")
    await bench.ask(key)
    bench.press("enter")
    await bench.reached("acquire_named_lease")
    bench.press("ctrl+q")
    # A key held down is one quit, until the operator has been told.
    bench.press("ctrl+q", "ctrl+q")
    await bench.stays_open()
    assert bench.toasts("warning") == 0
    await until(lambda: bench.toasts("warning") == 1)
    await bench.stays_open()
    bench.press("ctrl+q")
    await until(lambda: bench.quit)
    assert bench.core.written() == []
    assert "quit_before_decision_confirmed" in caplog.messages


async def test_a_second_quit_before_the_notice_starts_no_second_wait(bench):
    lease = bench.hold("acquire_named_lease")
    await bench.ask("a")
    bench.press("enter", "ctrl+q")
    await bench.reached("acquire_named_lease")
    await bench.stays_open()
    bench.press("ctrl+q")
    await bench.stays_open()
    assert not bench.app._may_leave
    with bench.core_unreachable():
        lease.set()
        await until(lambda: not _sending(bench))
        await bench.stays_open()
    assert bench.toasts("error") + bench.toasts("warning") == 2  # not three


@DECISIONS
async def test_a_key_held_down_does_not_leave_without_the_decision(bench, monkeypatch, key):
    """Not when the notice comes while it is held, either."""
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.3)
    bench.hold("acquire_named_lease")
    await bench.ask(key)
    bench.press("enter")
    await bench.reached("acquire_named_lease")
    await _hold_ctrl_q(bench, until=lambda: bench.app._may_leave)
    await bench.stays_open()
    bench.press("ctrl+q")
    await until(lambda: bench.quit)


@DECISIONS
async def test_a_key_held_down_does_not_leave_when_the_decision_fails(bench, key):
    await bench.ask(key)
    bench.core.leases[LEASE_NAME] = ("theirs", bench.core.now + 300)
    bench.press("enter")
    await _hold_ctrl_q(bench, until=lambda: bench.toasts("warning") == 2)
    await bench.stays_open()
    bench.press("ctrl+q")
    await until(lambda: bench.quit)


def test_a_held_key_repeats_sooner_than_the_bench_takes_for_a_new_press():
    assert QUIT_REPEAT_SECONDS > 0.66  # X11's default delay


async def test_the_operator_is_told_for_as_long_as_the_quit_waits(bench, monkeypatch):
    """Not longer: "waiting" beside "not quitting" would be wrong."""
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.05)
    monkeypatch.setattr("nthlayer_bench.app.QUIT_REMINDER_SECONDS", 0.2)
    lease = bench.hold("acquire_named_lease")
    await bench.ask("a")
    shown = []
    notify = bench.app.notify
    monkeypatch.setattr(bench.app, "notify", lambda *args, **kwargs: (
        shown.append((kwargs.get("title"), kwargs.get("timeout"))), notify(*args, **kwargs)))
    bench.press("enter", "ctrl+q")
    await until(lambda: len(shown) == 3)
    assert shown == [("Quitting", 0.2)] * 3
    with bench.core_unreachable():
        lease.set()
        await until(lambda: ("Not quitting", 60.0) in shown)
    await bench.stays_open(0.5)
    assert shown[-1] == ("Not quitting", 60.0)


async def test_what_the_operator_was_told_holds_for_that_quit_only(bench, monkeypatch):
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.2)
    lease = bench.hold("acquire_named_lease")
    await bench.ask("a")
    bench.press("enter", "ctrl+q")
    await until(lambda: bench.toasts("warning") == 1)
    with patch.object(bench.client, "submit_verdict", _unreachable):
        lease.set()
        await until(lambda: not _sending(bench))
    await bench.stays_open()
    # The next quit waits as the first did.
    answer = bench.hold("submit_verdict")
    bench.press("a", "ctrl+q")
    await bench.reached("submit_verdict")
    bench.press("ctrl+q")
    await bench.stays_open(0.05)
    answer.set()
    await until(lambda: bench.quit)
    assert bench.decided("a")


@DECISIONS
@QUITS
@pytest.mark.parametrize("together", [False, True], ids=["later", "at-once"])
@pytest.mark.parametrize("read", ["whoami", "get_case"])
async def test_a_quit_waits_for_the_read_before_a_retry(bench, key, read, together, quit_keys):
    """The operator has decided already: no dialog asks again, and leaving the
    case takes nothing back."""
    await _leave_a_retry(bench, key)
    answer = bench.hold(read)
    before = bench.calls(read)
    if together:
        bench.press(key, *quit_keys)
    else:
        bench.press(key)
        await bench.reached(read, before + 1)
        bench.press(*quit_keys)
    await bench.reached(read, before + 1)
    await bench.stays_open()
    answer.set()
    await until(lambda: bench.quit)
    assert bench.decided(key)


@DECISIONS
@QUITS
@pytest.mark.parametrize("why", ["closed", "unread", "refused", "another proposal"])
async def test_the_bench_stays_open_when_a_retry_was_not_sent(bench, monkeypatch, key, why, quit_keys):
    """The case was closed meanwhile, core no longer answers one of the reads, or
    respond has made another proposal."""
    await _leave_a_retry(bench, key)
    if why == "closed":
        bench.core.case.update(state="resolved", resolution_id="vrd-theirs")
    elif why == "another proposal":
        bench.core.rows.append(produced("remediation_proposed", 5) | {"id": "vrd-newer"})
    read = bench.hold("whoami")
    before = bench.calls("whoami")
    bench.press(key)
    await bench.reached("whoami", before + 1)
    bench.press(*quit_keys)
    await until(lambda: bench.app._quitting)
    shown = len(bench.app._notifications)
    if why == "unread":
        monkeypatch.setattr(bench.client, "get_case", _unreachable)
    elif why == "refused":
        bench.client.whoami_fails = True
    read.set()
    # Why, and that the Bench is open because of it. The dialog on the new
    # proposal is a why, where it can be shown.
    asks = why == "another proposal" and quit_keys == ["ctrl+q"]
    await until(lambda: len(bench.app._notifications) == shown + (1 if asks else 2))
    await bench.stays_open()
    assert isinstance(bench.app.screen, ModalScreen) is asks
    assert bench.core.written() == []


@DECISIONS
@QUITS
@pytest.mark.parametrize("fails", ["unreachable", "raises"])
async def test_the_bench_stays_open_when_a_decision_fails_wherever_the_operator_is(
        bench, monkeypatch, key, quit_keys, fails):
    lease = bench.hold("acquire_named_lease")
    await bench.ask(key)
    bench.press("enter")
    await bench.reached("acquire_named_lease")
    bench.press(*quit_keys)
    await until(lambda: bench.app._quitting)
    if fails == "raises":
        for write in ("submit_verdict", "apply_override"):
            monkeypatch.setattr(bench.client, write, AsyncMock(side_effect=RuntimeError))
    with bench.core_unreachable() if fails == "unreachable" else nullcontext():
        lease.set()
        await until(lambda: len(bench.app._notifications) == 2)
        await bench.stays_open()
    assert bench.core.written() == []


@QUITS
@pytest.mark.parametrize(("key", "half_done"), [("a", False), ("x", False), ("x", True)],
                         ids=["approve", "reject", "half-done reject"])
async def test_the_bench_stays_open_when_a_retry_fails_again(bench, key, half_done, quit_keys):
    if half_done:
        fails = patch.object(bench.client, "resolve_case", _unreachable)
        await bench.ask(key)
        with fails:
            bench.press("enter")
            await until(lambda: len(bench.app._notifications) == 1)
            await until(lambda: not _sending(bench))
    else:
        fails = bench.core_unreachable()
        await _leave_a_retry(bench, key)
    written = bench.core.written()
    read = bench.hold("whoami")
    before = bench.calls("whoami")
    bench.press(key)
    await bench.reached("whoami", before + 1)
    bench.press(*quit_keys)
    await until(lambda: bench.app._quitting)
    shown = len(bench.app._notifications)
    with fails:
        read.set()
        await until(lambda: len(bench.app._notifications) == shown + 2)
        await bench.stays_open()
    assert bench.core.written() == written
    assert bench.core.case["state"] != "resolved"


@DECISIONS
@QUITS
async def test_a_retry_of_what_core_took_lets_the_bench_quit(bench, key, quit_keys):
    """Core stored the decision and its answer was lost: a retry finds it."""
    write = {"a": "submit_verdict", "x": "apply_override"}[key]
    take = getattr(bench.client, write)

    async def lose_the_answer(*args) -> APIResult:
        await take(*args)
        return await _unreachable()

    await bench.ask(key)
    with patch.object(bench.client, write, lose_the_answer):
        bench.press("enter", "ctrl+q")
        await until(lambda: len(bench.app._notifications) == 2)
    await bench.stays_open()
    assert len(bench.core.written()) == 1
    read = bench.hold("whoami")
    before = bench.calls("whoami")
    bench.press(key)
    await bench.reached("whoami", before + 1)
    bench.press(*quit_keys)
    await bench.stays_open()
    read.set()
    await until(lambda: bench.quit)
    assert bench.decided(key)


@pytest.mark.parametrize(("reopened", "waits_in"), [
    (False, "whoami"), (False, "get_case"), (False, "resolve_case"), (True, "resolve_case")])
@QUITS
async def test_a_reject_left_half_done_is_finished_before_the_quit(
        bench, quit_keys, reopened, waits_in):
    """Its override is stored and its case still open: core failed in between."""
    await bench.ask("x")
    with patch.object(bench.client, "resolve_case", _unreachable):
        bench.press("enter", "ctrl+q")
        await until(lambda: len(bench.app._notifications) == 2)
        await bench.stays_open()
    assert bench.core.written() == ["override"] and bench.core.case["state"] != "resolved"
    if reopened:
        bench.press("escape")
        await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
        await bench.app.push_screen(CaseDetailScreen(bench.client, CASE_ID))
    answer = bench.hold(waits_in)
    before = bench.calls(waits_in)
    bench.press("x")
    await bench.reached(waits_in, before + 1)
    bench.press(*quit_keys)
    await bench.stays_open()
    answer.set()
    await until(lambda: bench.quit)
    assert bench.decided("x")


@pytest.mark.parametrize(("retried", "other"), [("a", "x"), ("x", "a")])
async def test_a_retry_of_one_decision_is_none_of_the_other(bench, retried, other):
    """The other one still has a dialog to ask in, so nothing is decided."""
    await _leave_a_retry(bench, retried)
    bench.hold("get_case")
    before = bench.calls("get_case")
    bench.press(other)
    await bench.reached("get_case", before + 1)
    bench.press("ctrl+q")
    await until(lambda: bench.quit)


@DECISIONS
@pytest.mark.parametrize("left", [False, True], ids=["on-the-case", "left"])
async def test_a_retry_that_finds_another_proposal_is_not_sent(bench, key, left):
    """On the case the dialog asks about the new one. Elsewhere it would cover
    whatever the operator is doing, so they are told instead."""
    await _leave_a_retry(bench, key)
    shown = bench.toasts("warning")
    bench.core.rows.append(produced("remediation_proposed", 5) | {"id": "vrd-newer"})
    read = bench.hold("get_case")
    before = bench.calls("get_case")
    bench.press(key)
    await bench.reached("get_case", before + 1)
    if left:
        bench.press("escape")
        await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
    read.set()
    if left:
        await until(lambda: bench.toasts("warning") == shown + 1)
        assert isinstance(bench.app.screen, CaseBenchScreen)
    else:
        await until(lambda: isinstance(bench.app.screen, ModalScreen))
        assert bench.app.screen._target.remediation_id == "vrd-newer"
        assert bench.toasts("warning") == shown
    assert bench.core.written() == []


@DECISIONS
@pytest.mark.parametrize("left", [False, True], ids=["on-the-case", "left"])
@pytest.mark.parametrize("ends", ["sent", "closed", "unread", "refused"])
async def test_what_became_of_a_retry_names_a_case_that_is_not_shown(
        bench, monkeypatch, key, ends, left):
    await _leave_a_retry(bench, key)
    said = []
    notify = bench.app.notify
    monkeypatch.setattr(bench.app, "notify", lambda message, **kwargs: (
        said.append(message), notify(message, **kwargs)))
    read = bench.hold("whoami")
    before = bench.calls("whoami")
    bench.press(key)
    await bench.reached("whoami", before + 1)
    if left:
        bench.press("escape")
        await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
    if ends == "closed":
        bench.core.case.update(state="resolved", resolution_id="vrd-theirs")
    elif ends == "unread":
        monkeypatch.setattr(bench.client, "get_case", _unreachable)
    elif ends == "refused":
        bench.client.whoami_fails = True
    read.set()
    await until(lambda: said)
    assert said[0].startswith(f"Case {CASE_ID}: ") is left


@DECISIONS
async def test_leaving_the_case_as_it_is_first_read_says_nothing(bench, key):
    """The read may end between the screen leaving and its workers stopping."""
    bench.press(key, "escape")
    await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
    await until(lambda: not _decisions_in_flight(bench.app))
    await bench.stays_open()
    assert len(bench.app._notifications) == 0
    assert isinstance(bench.app.screen, CaseBenchScreen)


@DECISIONS
async def test_the_review_of_the_case_does_not_stop_the_question(bench, key):
    read = bench.hold("get_case")
    bench.press(key)
    await bench.reached("get_case")
    bench.press("r")
    await until(lambda: isinstance(bench.app.screen, CaseReviewScreen))
    read.set()
    await until(lambda: isinstance(bench.app.screen, ModalScreen))


@DECISIONS
async def test_the_case_is_free_again_after_a_retry_that_outlived_it(bench, key):
    await _leave_a_retry(bench, key)
    case = bench.app.screen
    read = bench.hold("get_case")
    before = bench.calls("get_case")
    bench.press(key)
    await bench.reached("get_case", before + 1)
    bench.press("escape")
    await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
    await bench.stays_open(0.1)  # the screen is unmounted by now
    assert not case.is_running
    assert _decisions_in_flight(bench.app) == {CASE_ID}
    read.set()
    await until(lambda: bench.decided(key))
    await until(lambda: _decisions_in_flight(bench.app) == set())


@DECISIONS
async def test_the_bench_stays_open_when_another_decision_was_in_the_way(bench, key):
    await bench.ask(key)
    case = bench.app.screen_stack[-2]
    assert case._claim_decision()
    bench.press("enter", "ctrl+q")
    await until(lambda: bench.toasts("warning") == 2)
    await bench.stays_open()
    assert bench.core.written() == []


@DECISIONS
async def test_a_decision_not_confirmed_before_the_quit_does_not_keep_it(bench, key):
    """The operator has seen that one."""
    await _leave_a_retry(bench, key)
    bench.press("ctrl+q")
    await until(lambda: bench.quit)


async def test_a_quit_does_not_wait_for_a_widget_that_is_stuck(bench, monkeypatch, caplog):
    monkeypatch.setattr("nthlayer_bench.quitting.KEYS_SECONDS", 0.05)
    stuck = asyncio.Event()
    bench.app.screen.call_later(stuck.wait)
    bench.press("ctrl+q")
    await until(lambda: bench.quit)
    assert "quit_did_not_wait_for_every_key" in caplog.messages
    stuck.set()


@pytest.mark.parametrize("key", ["a", "x"])
@pytest.mark.parametrize("keys", [["ctrl+q"], ["escape", "q"], ["q", "q"]], ids=str)
async def test_with_nothing_decided_a_quit_waits_for_nothing(bench, key, keys):
    """Neither a slow read of the case nor what it would then ask."""
    bench.hold("get_case")
    bench.press(key)
    await bench.reached("get_case")
    bench.press(*keys)
    await until(lambda: bench.quit)
    assert bench.core.written() == []


async def test_the_next_quit_has_its_own_time_before_the_notice(bench, monkeypatch):
    monkeypatch.setattr("nthlayer_bench.app.QUIT_NOTICE_SECONDS", 0.6)
    await bench.ask("a")
    bench.core.leases[LEASE_NAME] = ("theirs", bench.core.now + 300)
    bench.press("enter", "ctrl+q")
    await until(lambda: bench.toasts("warning") == 2)
    await bench.stays_open(0.3)
    bench.hold("whoami")
    started = asyncio.get_running_loop().time()
    bench.press("a", "ctrl+q")
    await until(lambda: bench.app._may_leave)
    assert asyncio.get_running_loop().time() - started >= 0.55


async def test_a_notice_that_comes_as_the_wait_ends_is_dropped(bench):
    """Else the next quit would cut off a decision, and the notice repeat."""
    bench.app._offer_to_leave()
    assert bench.toasts("warning") == 0
    assert not bench.app._may_leave and bench.app._quit_notice is None


def test_the_outcomes_that_let_the_bench_quit():
    """Those in which core has the decision as the operator meant it."""
    def confirmed(messages):
        return {outcome for outcome, (severity, _) in messages.items() if severity == "information"}

    assert confirmed(remediation_reject.OUTCOME_MESSAGES) == {RejectOutcome.CLOSED}
    assert confirmed(remediation_approve.OUTCOME_MESSAGES) == {
        ApproveOutcome.APPROVED, ApproveOutcome.ALREADY_APPROVED}


@pytest.mark.parametrize("key", ["a", "x"])
async def test_a_quit_from_an_open_dialog_decides_nothing(bench, key):
    await bench.ask(key)
    assert isinstance(bench.app.screen, ModalScreen)
    assert bench.app._not_taken == 0  # asking is no decision
    bench.press("o", "k", "ctrl+q")
    await until(lambda: bench.quit)
    assert bench.core.written() == []


async def test_a_quit_from_the_queue(bench):
    bench.press("escape")
    await until(lambda: isinstance(bench.app.screen, CaseBenchScreen))
    bench.press("q")
    await until(lambda: bench.quit)


async def _hold_ctrl_q(bench: Bench, until) -> None:
    """Until then, and on for some repeats."""
    more = 10
    async with asyncio.timeout(10):
        while more:
            bench.press("ctrl+q")
            await asyncio.sleep(0.03)
            more -= bool(until())


async def _leave_a_retry(bench: Bench, key: str) -> None:
    await bench.ask(key)
    with bench.core_unreachable():
        bench.press("enter")
        case = bench.app.screen_stack[-2]
        await until(lambda: case.has_pending_approval or case.has_pending_reject)
        await until(lambda: not _sending(bench))


def _sending(bench: Bench) -> bool:
    return bool(decisions_being_sent(bench.app))


async def _unreachable(*_args) -> APIResult:
    await asyncio.sleep(0)
    return APIResult(ok=False, status_code=0, error="connection_failed")
