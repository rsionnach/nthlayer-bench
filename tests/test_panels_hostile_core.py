"""Every panel, screen and toast against what core may really send.

Core's POST /verdicts checks that ``id``, ``type`` and ``created_at`` are
non-blank strings and stores the rest as sent (nthlayer-core server.py,
post_verdict and _missing_strings), so the shapes below are ones it returns.
nthlayer-common's client turns the transport errors it knows into results,
and lets others through (httpx.ReadError: core dropped the connection while
answering).
"""
from __future__ import annotations

import asyncio
import unicodedata
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from core_auth import WHOAMI
from deciding_core import LEASE
from nthlayer_common.api_client import APIResult
from textual import events
from textual.app import App, ComposeResult
from textual.widgets import Static

from nthlayer_bench import widgets
from nthlayer_bench.app import BenchApp, ConnectionState, ConnectionStatus
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.sre.escalation import EscalationMonitor
from nthlayer_bench.sre.remediation_approve import ApproveOutcome, load_approve_target
from nthlayer_bench.sre.remediation_reject import RejectOutcome, load_reject_target
from nthlayer_bench.widgets import (
    CaseBenchPanel,
    CaseBriefPanel,
    CaseReviewPanel,
    ReasoningCapturePanel,
    SituationBoardPanel,
    TrackRecordPanel,
)

REAL_POLL = EscalationMonitor.poll
AT = "2026-12-27T01:00:00Z"
# "[/red]" closes a tag nothing opened: read as markup, it raises.
ESCAPES = "\x1b[2J \x9b2J \x1b]0;t\x07 \u202e [/red]"


def _ok(data) -> APIResult:
    return APIResult(ok=True, status_code=200, data=data)


def _verdict(vid: str, vtype: str, **fields) -> dict:
    return {"id": vid, "type": vtype, "created_at": AT, "service": "svc",
            "subject": {"type": vtype}, "judgment": {"reasoning": "r"}, **fields}


def _core(anchor: dict | None = None, *children: dict, **case) -> MagicMock:
    """A core client holding one case with this verdict chain."""
    anchor = anchor or _verdict("v-0", "quality_breach")
    client = MagicMock()
    case = {"id": "c-1", "kind": "breach", "created_at": AT, "service": "svc", "state": "pending",
            "priority": "P1", "underlying_verdict": "v-0", **case}
    chain = [anchor, *children]
    client.get_case = AsyncMock(return_value=_ok(case))
    client.get_cases = AsyncMock(return_value=_ok([case]))
    client.get_verdict = AsyncMock(return_value=_ok(anchor))
    client.get_descendants = AsyncMock(return_value=_ok(list(children)))
    client.get_verdicts = AsyncMock(return_value=_ok(chain))
    client.get_portfolio = AsyncMock(return_value=_ok(None))
    client.get_assessments = AsyncMock(return_value=_ok([]))
    return client


def _broken(exc: Exception) -> MagicMock:
    client = MagicMock()
    for name in ("get_case", "get_cases", "get_verdict", "get_descendants", "get_verdicts",
                 "get_portfolio", "get_assessments", "submit_verdict"):
        setattr(client, name, AsyncMock(side_effect=exc))
    return client


PANELS = {
    "queue": CaseBenchPanel,
    "board": SituationBoardPanel,
    "brief": lambda client: CaseBriefPanel(client, "c-1"),
    "review": lambda client: CaseReviewPanel(client, "c-1"),
    "notes": lambda client: ReasoningCapturePanel(client, "c-1"),
    "track record": TrackRecordPanel,
}
assert len(PANELS) == 6
# A new panel belongs in PANELS too.
assert len(PANELS) == len(widgets.__all__)


class _Harness(App):
    def __init__(self, panel) -> None:
        super().__init__()
        self._panel = panel

    def compose(self) -> ComposeResult:
        yield self._panel


def _error(panel) -> str:
    return str(panel.query_one("#error", Static).content)


@pytest.mark.parametrize("name", PANELS)
async def test_a_dropped_connection_is_shown_and_the_next_refresh_recovers(name, caplog):
    client = _broken(httpx.ReadError("dropped\x1b[2J" + "x" * 5000))
    panel = PANELS[name](client)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        error = _error(panel)
        assert "ReadError" in error and "dropped" in error
        assert "\x1b" not in error
        assert len(error) < 300
        assert any(r.levelname == "ERROR" and r.exc_info[0] is httpx.ReadError
                   for r in caplog.records)
        broken = panel._client
        caplog.clear()
        await panel._refresh()
        assert not caplog.records  # logged once while it lasts
        panel._client = _core()
        await panel._refresh()
        assert _error(panel) == ""
        panel._client = broken
        await panel._refresh()
        assert any(r.exc_info for r in caplog.records)  # a new outage is news


@pytest.mark.parametrize("name", PANELS)
async def test_an_error_core_words_itself_is_shown_without_its_escapes(name):
    """The client passes on core's ``error``, or a gateway's page, as sent."""
    refused = AsyncMock(return_value=APIResult(ok=False, status_code=500, error=ESCAPES))
    client = MagicMock(get_case=refused, get_cases=refused, get_verdicts=refused,
                       get_assessments=refused)
    panel = PANELS[name](client)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        assert "[2J" in _error(panel)
        assert _controls(_error(panel)) == []


@pytest.mark.parametrize("name", PANELS)
async def test_a_panel_that_closes_while_core_drops_the_connection_does_not_raise(name):
    panel = PANELS[name](_core())
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel.remove()
        panel._client = _broken(httpx.ReadError("dropped"))
        await panel._refresh()


@pytest.mark.parametrize("slow", ["the first read", "a later read"])
@pytest.mark.parametrize("name", PANELS)
async def test_a_panel_answers_the_operator_while_core_is_slow(name, slow):
    """A read awaited in the panel's own message loop would hold up its keys,
    and leaving its screen, until core answered [opensrm-is3o]."""
    reading, release = asyncio.Event(), asyncio.Event()

    async def held(*_args, **_kwargs):
        reading.set()
        await release.wait()
        return _ok([])

    core = MagicMock(get_case=held, get_cases=held, get_verdicts=held, get_assessments=held)
    panel = PANELS[name](core if slow == "the first read" else _core())
    panel._refresh_seconds = 0.05
    async with _Harness(panel).run_test() as pilot:
        try:
            if slow == "a later read":
                await pilot.pause()
                await pilot.pause()  # the first one is over
            panel._client = core
            async with asyncio.timeout(5):
                await reading.wait()
                answered = asyncio.Event()
                panel.call_later(answered.set)
                await answered.wait()
        finally:
            release.set()


TRIAGE = _verdict("v-1", "triage")
SHAPES = {
    "judgment is a string": (_verdict("v-0", "quality_breach", judgment="text"),),
    "confidence is text": (
        None, TRIAGE, _verdict("v-2", "investigation", judgment={"reasoning": "r", "confidence": "high"})),
    "blast radius holds numbers": (
        None, _verdict("v-1", "triage", metadata={"custom": {"result": {"blast_radius": [1, {"a": 2}]}}})),
    "blast radius is a number": (
        None, _verdict("v-1", "triage", metadata={"custom": {"result": {"blast_radius": 7}}})),
    "metadata is a list": (None, _verdict("v-1", "triage", metadata=[1])),
    "subject is a string": (None, _verdict("v-1", "triage", subject="s")),
}
assert len(SHAPES) == 6


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("name", PANELS)
async def test_no_verdict_core_accepts_ends_the_app(name, shape):
    """run_test re-raises whatever ended the app."""
    panel = PANELS[name](_core(*SHAPES[shape]))
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        await pilot.pause()
        assert _error(panel) == ""


def _controls(text: str) -> list[str]:
    """Characters a terminal acts on; a line break is the only one allowed."""
    return [c for c in text if c != "\n" and unicodedata.category(c) in ("Cc", "Cf")]


async def test_no_screen_passes_an_escape_sequence_to_the_terminal():
    from nthlayer_bench.screens.case_review import CaseReviewScreen
    from nthlayer_bench.screens.situation_board import SituationBoardScreen
    from nthlayer_bench.screens.track_record import TrackRecordScreen

    e = ESCAPES
    chain = [
        _verdict("v-0", "quality_breach", service=e, subject={"type": "quality_breach", "summary": e},
                 judgment={"reasoning": e}, metadata={"custom": {"severity": "high"}}),
        _verdict("v-1", "triage", judgment={"reasoning": e},
                 metadata={"custom": {"result": {"severity": 1, "blast_radius": [e]}}}),
        _verdict("v-2", "investigation", judgment={"reasoning": e, "confidence": 0.5}),
        _verdict("v-3", "remediation", judgment={"reasoning": e},
                 metadata={"custom": {"proposed_action": e, "target": e}}),
        _verdict("v-4", "operator_note", judgment={"reasoning": e},
                 metadata={"custom": {"author": e}}),
        # Just rejected, by an override that quotes the same text.
        _verdict("v-5", "remediation", service=e, created_at=datetime.now(timezone.utc).isoformat(),
                 producer={"system": "nthlayer-respond"}, judgment={"confidence": 0.9},
                 metadata={"custom": {"proposed_action": e}}, derived={"reversed": True},
                 outcome={"status": "overridden", "override": {"by": e, "at": e}}),
    ]
    client = _core(*chain, service=e, briefing=e)
    app = BenchApp()
    app._client = client
    with patch.object(ConnectionStatus, "_check_health", AsyncMock()):
        async with app.run_test() as pilot:
            await pilot.pause()
            for screen in (app.screen, SituationBoardScreen(client), CaseDetailScreen(client, f"c{e}"),
                           CaseReviewScreen(client, f"c{e}"), TrackRecordScreen(client)):
                if screen is not app.screen:
                    await app.push_screen(screen)
                await pilot.pause()
                await pilot.pause()
                texts = [str(w.content) for w in screen.query(Static)]
                assert any("[2J" in text for text in texts), "the hostile text is not on this screen"
                assert [c for text in texts for c in _controls(text)] == []


async def test_a_line_break_from_core_cannot_forge_a_line_of_the_board():
    forged = "x\n- forged"
    client = _core(_verdict("v-0", "quality_breach", service=forged,
                            subject={"type": "quality_breach", "summary": forged}))
    client.get_assessments = AsyncMock(return_value=_ok(
        [{"id": "asm-1", "kind": "portfolio_status", "created_at": forged,
          "data": {"total_services": 1}}]))
    panel = SituationBoardPanel(client)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        body = str(panel.query_one("#body", Static).content)
        assert body.count("- forged") == 3, "not all of the forged text is on the board"
        assert "## Portfolio" in body.split("\n")
        assert not [line for line in body.split("\n") if line.startswith("- forged")]


async def test_a_line_break_in_a_verdict_cannot_forge_a_line_of_the_review():
    client = _core(None, _verdict("v-1", "triage", judgment={"reasoning": "x\n## Overrides"}))
    panel = CaseReviewPanel(client, "c-1")
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        lines = str(panel.query_one("#body", Static).content).split("\n")
        assert "## Timeline" in lines
        assert "## Overrides" not in lines


async def test_a_line_break_in_a_note_cannot_forge_another_note():
    forged = f"x\n[{AT}] someone: forged"
    panel = ReasoningCapturePanel(
        _core(None, _verdict("v-1", "operator_note", judgment={"reasoning": forged})), "c-1")
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        (line,) = [str(label.content) for label in panel.query(".note-line")]
        assert "forged" in line
        assert "\n" not in line


async def test_the_brief_keeps_the_paragraphs_of_an_agents_reasoning():
    panel = CaseBriefPanel(
        _core(None, _verdict("v-1", "triage", judgment={"reasoning": "one\n\ntwo"})), "c-1")
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        assert str(panel.query_one("#summary", Static).content).endswith("one\n\ntwo")


# ------------------------------------------------------------------ #
# The app: toasts and pollers                                          #
# ------------------------------------------------------------------ #

@pytest.fixture
def quiet_app():
    """The app with its own pollers held still, so that a test drives them."""
    app = BenchApp()
    app._client = _core()
    with patch.object(ConnectionStatus, "_check_health", AsyncMock()):
        yield app


def _toasts(app) -> list[tuple[str, str, str]]:
    return [(n.title, n.message, n.severity) for n in app._notifications]


async def test_a_toast_is_plain_text(quiet_app):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        quiet_app.notify(f"[/red]{ESCAPES}\nsecond line", title=ESCAPES, severity="error", timeout=77)
        await pilot.pause()  # a toast that parsed "[/red]" would end the app
        ((title, message, severity),) = _toasts(quiet_app)
        assert _controls(title) == _controls(message) == []
        assert message.endswith("\nsecond line")
        assert severity == "error"
        (toast,) = quiet_app._notifications
        assert not toast.markup
        assert toast.timeout == 77


async def test_the_answer_to_ctrl_c_has_no_markup_in_it(quiet_app):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        await pilot.press("ctrl+c")
        await pilot.pause()
        ((_, message, _),) = _toasts(quiet_app)
        assert "quit" in message
        assert "[" not in message


async def test_the_word_on_a_saved_screenshot_has_no_markup_in_it(quiet_app):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        quiet_app.post_message(events.DeliveryComplete("key", Path("/tmp/a.svg"), "screenshot"))
        await pilot.pause()
        ((_, message, _),) = _toasts(quiet_app)
        assert "/tmp/a.svg" in message
        assert "[" not in message


@pytest.mark.parametrize(("path", "name", "toasts"), [
    (None, "screenshot", 1),  # delivered through a browser: Textual's own words
    (Path("/tmp/a.txt"), "report", 0),
])
async def test_only_a_screenshot_saved_to_a_file_is_reworded(quiet_app, path, name, toasts):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        quiet_app.post_message(events.DeliveryComplete("key", path, name))
        await pilot.pause()
        messages = [message for _, message, _ in _toasts(quiet_app)]
        assert len(messages) == toasts
        assert not [m for m in messages if "None" in m]


async def test_failing_breach_alerts_are_announced_once_until_core_answers(
        quiet_app, monkeypatch, caplog):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        dropped = httpx.ReadError("dropped")
        unreachable = APIResult(ok=False, status_code=0, error="connection_failed")
        quiet_app._client.get_verdicts = AsyncMock(
            side_effect=[_ok([]), dropped, dropped, unreachable, dropped, _ok([]), _ok([]), dropped])
        # conftest.py stubs poll for every test but the monitor's own.
        monkeypatch.setattr(EscalationMonitor, "poll", REAL_POLL)
        for _ in range(8):
            await quiet_app._poll_escalations()
        await pilot.pause()
        assert [severity for _, _, severity in _toasts(quiet_app)] == [
            "error", "information", "error"]
        assert len([r for r in caplog.records if r.exc_info and r.exc_info[1] is dropped]) == 2


async def test_a_failing_drain_does_not_end_the_app(quiet_app, caplog):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        quiet_app._write_queue = MagicMock()
        quiet_app._write_queue.__len__.return_value = 1
        quiet_app._write_queue.drain = AsyncMock(side_effect=RuntimeError("boom"))
        await quiet_app._drain_write_queue()
        assert any(r.exc_info and r.exc_info[0] is RuntimeError for r in caplog.records)


@pytest.mark.parametrize(("exc", "logged"), [
    (httpx.InvalidURL("bad"), True),
    (RuntimeError("boom"), True),
    (httpx.ConnectError("refused"), False),  # core is down: no news
])
async def test_a_health_check_that_raises_reads_as_no_connection_and_goes_on(exc, logged, caplog):
    status = ConnectionStatus("http://test:8000")
    with (
        patch("nthlayer_bench.app.httpx.AsyncClient", side_effect=exc),
        patch.object(status, "set_timer") as set_timer,
    ):
        await status._check_health()
        await status._check_health()
    assert status.state is ConnectionState.DISCONNECTED
    assert set_timer.call_count == 2
    assert len([r for r in caplog.records if r.exc_info]) == (1 if logged else 0)


async def test_a_health_check_failure_that_comes_back_is_logged_again(caplog):
    status = ConnectionStatus("http://test:8000")
    healthy = MagicMock()
    healthy.__aenter__.return_value.get = AsyncMock(return_value=httpx.Response(200))
    boom = RuntimeError("boom")
    with (
        patch("nthlayer_bench.app.httpx.AsyncClient", side_effect=[boom, healthy, boom]),
        patch.object(status, "set_timer"),
    ):
        await status._check_health()
        await status._check_health()
        assert status.state is ConnectionState.CONNECTED
        await status._check_health()
    assert len([r for r in caplog.records if r.exc_info]) == 2


# ------------------------------------------------------------------ #
# Reject, approve and notes: a connection dropped mid-answer           #
# ------------------------------------------------------------------ #

@pytest.fixture
async def detail(quiet_app):
    async with quiet_app.run_test() as pilot:
        await pilot.pause()
        screen = CaseDetailScreen(quiet_app._client, "c-1")
        await quiet_app.push_screen(screen)
        await pilot.pause()
        yield quiet_app, screen, pilot


@pytest.mark.parametrize(("answer", "reason", "logged"), [
    ({"side_effect": httpx.ReadError("dropped")}, "ReadError: dropped", True),
    ({"return_value": APIResult(ok=False, status_code=404, error="not_found")}, "c-1", False),
])
@pytest.mark.parametrize("key", ["x", "a"])
async def test_a_failed_read_reports_and_frees_the_case(detail, caplog, key, answer, reason, logged):
    app, screen, pilot = detail
    caplog.clear()
    screen._client = MagicMock(get_case=AsyncMock(**answer),
                               whoami=AsyncMock(return_value=WHOAMI["token_operator"]))
    await pilot.press(key)
    await pilot.pause()
    ((_, message, severity),) = _toasts(app)
    assert severity == "error"
    assert message.endswith(reason)
    assert any(r.exc_info for r in caplog.records) is logged
    assert screen._claim_decision()  # not still held by the failed read


def _core_with_a_proposal(**writes: AsyncMock) -> MagicMock:
    """Core holding a pending respond proposal, which x and a act on."""
    proposal = _verdict(
        "v-3", "remediation", producer={"system": "nthlayer-respond"},
        judgment={"reasoning": "r", "confidence": 0.9}, outcome={"status": "pending"},
        metadata={"custom": {"proposed_action": "rollback", "target": "svc"}})
    core = _core(None, proposal)
    core.acquire_named_lease = AsyncMock(return_value=LEASE["granted"])
    core.release_named_lease = AsyncMock(return_value=LEASE["released"])
    for name, call in writes.items():
        setattr(core, name, call)
    return core


@pytest.mark.parametrize("exc", [httpx.ReadError("dropped"), ValueError("bad body")])
async def test_a_dropped_override_can_be_retried(detail, caplog, exc):
    app, screen, pilot = detail
    target, body = await load_reject_target(_core_with_a_proposal(), "c-1"), {"id": "override-v-3"}
    screen._client = _core_with_a_proposal(apply_override=AsyncMock(side_effect=exc))
    assert screen._claim_decision()
    await screen._write(target, body)
    await pilot.pause()
    assert screen.last_reject_outcome is RejectOutcome.UNREACHABLE
    assert screen._pending_reject == (target, body)
    assert any(r.exc_info and r.exc_info[1] is exc for r in caplog.records)
    assert [severity for _, _, severity in _toasts(app)] == ["error"]
    assert screen._claim_decision()


@pytest.mark.parametrize("override_recorded", [False, True])
async def test_a_dropped_resolve_does_not_put_the_override_in_doubt(detail, caplog, override_recorded):
    app, screen, pilot = detail
    target = await load_reject_target(_core_with_a_proposal(), "c-1")
    target = replace(target, override_recorded=override_recorded)
    screen._client = _core_with_a_proposal(
        apply_override=AsyncMock(return_value=_ok({"id": "override-v-3"})),
        resolve_case=AsyncMock(side_effect=httpx.ReadError("dropped")))
    assert screen._claim_decision()
    await screen._write(target, {"id": "override-v-3"})
    await pilot.pause()
    assert screen.last_reject_outcome is RejectOutcome.CASE_NOT_RESOLVED
    assert screen.has_pending_reject
    assert any("ReadError" in (r.args or ()) for r in caplog.records)
    assert [severity for _, _, severity in _toasts(app)] == ["error"]
    assert screen._claim_decision()


async def test_a_dropped_approval_can_be_retried(detail, caplog):
    app, screen, pilot = detail
    target = await load_approve_target(_core_with_a_proposal(), "c-1")
    verdict = {"id": "approval-v-3"}
    screen._client = _core_with_a_proposal(
        submit_verdict=AsyncMock(side_effect=httpx.ReadError("dropped")))
    assert screen._claim_decision()
    await screen._approve_write(target, verdict)
    await pilot.pause()
    assert screen.last_approve_outcome is ApproveOutcome.UNREACHABLE
    assert screen._pending_approval == (target, verdict)
    assert any(r.exc_info and r.exc_info[0] is httpx.ReadError for r in caplog.records)
    assert [severity for _, _, severity in _toasts(app)] == ["error"]
    assert screen._claim_decision()


# How core answers a verdict it already holds, sent again unchanged: server.py,
# post_verdict (PUT_DUPLICATE) since 5.2.0, and 409 before that.
@pytest.mark.parametrize("held", [
    APIResult(ok=True, status_code=200, data={"id": "vrd-1", "duplicate": True}),
    APIResult(ok=False, status_code=409, error="duplicate"),
])
@pytest.mark.parametrize("lost", [
    {"side_effect": httpx.ReadError("dropped")},
    {"return_value": APIResult(ok=False, status_code=0, error="connection_failed")},  # timed out
    {"return_value": APIResult(ok=False, status_code=504, error="gateway timeout")},
    # What the client returns when its retry of that 504 is rate limited.
    {"return_value": APIResult(ok=False, status_code=429, error="slow down")},
])
async def test_a_note_core_did_not_confirm_is_sent_again_under_its_first_id(detail, lost, held):
    app, screen, pilot = detail
    panel = screen.query_one(ReasoningCapturePanel)
    note = panel.query_one("#note-input")
    note.value = "send me"
    submit = panel._client.submit_verdict = AsyncMock(**lost)
    panel._cached_case = None  # not needed: the verdict was built and sent
    await panel._do_submit(panel._take_draft("send me"))
    assert (note.value, _error(panel)) == ("", "")
    assert len(app.write_queue) == 1
    app._client.submit_verdict = AsyncMock(return_value=held)
    await app._drain_write_queue()
    assert len(app.write_queue) == 0
    ((first,), _), ((again,), _) = submit.call_args, app._client.submit_verdict.call_args
    assert first["id"] == again["id"]


async def test_a_note_core_keeps_failing_to_store_says_why(detail):
    app, screen, pilot = detail
    panel = screen.query_one(ReasoningCapturePanel)
    note = panel.query_one("#note-input")
    note.value = "send me"
    app._client.submit_verdict = AsyncMock(
        return_value=APIResult(ok=False, status_code=500, error="internal_error"))
    await panel._do_submit(panel._take_draft("send me"))
    await app._drain_write_queue()
    await panel._refresh()
    assert app.write_queue.last_error in str(panel.query_one("#status", Static).content)
    assert "500" in app.write_queue.last_error


async def test_a_note_whose_case_could_not_be_read_stays_until_it_is_dealt_with(detail, caplog):
    _, screen, pilot = detail
    panel = screen.query_one(ReasoningCapturePanel)
    note = panel.query_one("#note-input")
    note.value = "keep me"
    with patch("nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
               AsyncMock(side_effect=httpx.ReadError("dropped"))):
        await panel._do_submit(panel._take_draft("keep me"))
    assert note.value == "keep me"
    assert any(r.exc_info and r.exc_info[0] is httpx.ReadError for r in caplog.records)
    assert "ReadError" in _error(panel)
    assert str(panel.query_one("#status", Static).content) == ""
    assert panel._submit_in_flight is False
    # The advice outlives a refresh, and an outage shown over it, but not its note.
    await panel._refresh()
    assert "ReadError" in _error(panel)
    panel._render_error("Core unreachable")
    await panel._refresh()
    assert "ReadError" in _error(panel)
    note.value = ""
    await pilot.pause()
    assert _error(panel) == ""
    await panel._refresh()
    assert _error(panel) == ""


async def test_a_dropped_note_the_operator_already_deleted_is_put_back(detail):
    """So that "Note kept" is true for as long as it is shown."""
    _, screen, pilot = detail
    panel = screen.query_one(ReasoningCapturePanel)
    note = panel.query_one("#note-input")
    note.value = "never mind"
    await pilot.pause()

    async def drop(*args, **kwargs):
        note.value = ""
        await pilot.pause()
        raise httpx.ReadError("dropped")

    with patch("nthlayer_bench.widgets.reasoning_capture.submit_operator_note", drop):
        await panel._do_submit(panel._take_draft("never mind"))
    await panel._refresh()
    await pilot.pause()
    assert note.value == "never mind"
    assert "ReadError" in _error(panel)
    note.value = ""
    await pilot.pause()
    assert _error(panel) == ""


async def test_a_panel_closed_during_a_submit_does_not_raise(detail):
    _, screen, pilot = detail
    panel = screen.query_one(ReasoningCapturePanel)
    note = panel.query_one("#note-input")
    note.value = "keep me"

    async def drop(*args, **kwargs):
        await panel.remove()
        raise httpx.ReadError("dropped")

    with patch("nthlayer_bench.widgets.reasoning_capture.submit_operator_note", drop):
        await panel._do_submit(panel._take_draft("keep me"))
    assert panel._submit_in_flight is False
