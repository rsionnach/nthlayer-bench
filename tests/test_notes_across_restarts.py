"""An operator's note across a restart of the Bench [opensrm-09d3]: the real
app, client and files, against a core that is down, hangs or answers."""
from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from nthlayer_common.api_client import CoreAPIClient
from textual.widgets._toast import Toast

from nthlayer_bench.app import BenchApp
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.sre.escalation import EscalationMonitor
from nthlayer_bench.sre.note_store import NoteStore, StoredNote
from nthlayer_bench.sre.operator_check import OperatorCheck
from nthlayer_bench.sre.operator_identity import operator_identity
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.widgets.reasoning_capture import ReasoningCapturePanel

CASE = {"id": "case-1", "service": "fraud-detect", "underlying_verdict": "vrd-anchor",
        "state": "pending", "priority": "P1", "created_at": "2026-12-30T10:00:00+00:00"}
ALICE = operator_identity("alice")


class Core:
    """Answers the Bench's requests. ``note`` is how it answers a new note."""

    def __init__(self) -> None:
        self.note = "stores"
        self.stored: dict[str, dict] = {}
        self.sent: list[str] = []  # ids, stored or not
        self.asked = asyncio.Event()

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/verdicts":
            self.asked.set()
            self.sent.append(json.loads(request.content)["id"])
            if self.note == "hangs":
                await asyncio.sleep(3600)
            if self.note == "down":
                raise httpx.ConnectError("refused", request=request)
            if self.note == "refuses":
                return httpx.Response(422, json={"error": "invalid_verdict"})
            verdict = json.loads(request.content)
            known = verdict["id"] in self.stored
            self.stored[verdict["id"]] = verdict
            return httpx.Response(200 if known else 201, json={"id": verdict["id"]})
        if request.url.path == "/cases/case-1":
            return httpx.Response(200, json=CASE)
        return httpx.Response(200, json=[])


@pytest.fixture
def store(tmp_path) -> NoteStore:
    return NoteStore(tmp_path / "notes", "http://core:8000")


def _app(core: Core, store: NoteStore | None, identity=ALICE, **options) -> BenchApp:
    app = BenchApp(
        core_url="http://core:8000", identity=identity, note_store=store, **options)
    app._client = CoreAPIClient(base_url="http://core:8000", max_retries=0)
    app._client._client = httpx.AsyncClient(
        transport=httpx.MockTransport(core), base_url="http://core:8000")
    return app


@asynccontextmanager
async def _case_open(app: BenchApp):
    async with app.run_test() as pilot:
        await pilot.pause()
        await app.push_screen(CaseDetailScreen(app.client, "case-1"))
        await pilot.pause()
        panel = app.screen.query_one(ReasoningCapturePanel)
        await panel._refresh()
        assert panel._cached_case == CASE
        yield pilot, panel


async def _send(pilot, panel: ReasoningCapturePanel, text: str) -> None:
    panel._note_input.value = text
    await panel._note_input.action_submit()
    await pilot.pause()


def _toasts(app: BenchApp) -> list[tuple[str, str]]:
    return [(n.severity, n.message) for n in app._notifications if n.title == "Unsent notes"]


def _on_disk(store: NoteStore, author: str = ALICE.recorded) -> list[str]:
    now = datetime.now(timezone.utc)
    return [n.verdict.judgment.reasoning for n in store.load(author, now).notes]


@pytest.mark.parametrize("quit_while", ["down", "hangs"])
def test_a_note_typed_while_core_is_out_reaches_it_from_the_next_bench(store, quit_while):
    """Each Bench in its own event loop, which ends as the real one does:
    whatever is still running is cancelled."""
    core = Core()

    async def first():
        core.note = quit_while
        async with _case_open(app := _app(core, store)) as (pilot, panel):
            await _send(pilot, panel, "looks like the deploy")
            await asyncio.wait_for(core.asked.wait(), 5)
            await pilot.pause()
            assert len(app.write_queue) == (1 if quit_while == "down" else 0)
            assert _on_disk(store) == ["looks like the deploy"]

    async def second():
        core.note = "stores"
        async with (app := _app(core, store)).run_test() as pilot:
            await pilot.pause()
            assert len(app.write_queue) == 1
            assert [severity for severity, _ in _toasts(app)] == ["information"]
            await app._drain_write_queue()
            assert len(app.write_queue) == 0

    asyncio.run(first())
    assert core.stored == {}
    # Core may have stored the note it never answered: the next Bench must
    # send it under the same id.
    (note,) = store.load(ALICE.recorded, datetime.now(timezone.utc)).notes
    assert core.sent == [note.verdict.id]
    asyncio.run(second())
    (verdict,) = core.stored.values()
    assert verdict["judgment"]["reasoning"] == "looks like the deploy"
    assert verdict["metadata"]["custom"]["author"] == ALICE.recorded
    assert verdict["parent_ids"] == ["vrd-anchor"]
    assert _on_disk(store) == []


@pytest.mark.parametrize(("answer", "input_left"), [("stores", ""), ("refuses", "a note")])
async def test_a_note_core_answered_is_not_on_disk(store, answer, input_left):
    core = Core()
    core.note = answer
    async with _case_open(app := _app(core, store)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        assert panel._note_input.value == input_left
        assert len(app.write_queue) == 0
        assert _on_disk(store) == []
        assert not panel._submit_in_flight


async def test_a_note_is_sent_under_the_id_it_has_on_disk(store):
    core = Core()
    core.note = "down"
    async with _case_open(app := _app(core, store)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        (queued,) = app.write_queue.pending()
        (stored,) = store.load(ALICE.recorded, datetime.now(timezone.utc)).notes
        assert queued.verdict.id == stored.verdict.id
        core.note = "stores"
        await app._drain_write_queue()
    assert list(core.stored) == [stored.verdict.id]


async def test_a_note_the_disk_refused_is_shown_as_such(store, tmp_path):
    (tmp_path / "notes").write_text("a file where the directory goes")
    core = Core()
    core.note = "down"
    async with _case_open(app := _app(core, store)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        assert len(app.write_queue) == 1
        assert app.write_queue.store_error in str(panel.query_one("#status").content)


async def test_a_note_with_no_store_is_shown_as_such():
    core = Core()
    core.note = "down"
    app = _app(core, None, no_note_store="no home directory")
    async with _case_open(app) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        assert len(app.write_queue) == 1
        assert "no home directory" in str(panel.query_one("#status").content)


async def test_a_case_no_note_can_be_built_from_leaves_the_input_free(store):
    """Its answer is a wrong shape. The next Enter must still do something."""
    async with _case_open(_app(Core(), store)) as (pilot, panel):
        panel._cached_case = ["not a case"]
        await _send(pilot, panel, "a note")
        await pilot.pause()
        assert (panel._note_input.value, panel._submit_in_flight) == ("a note", False)


def _leave(store: NoteStore, text: str, author: str, *, days: float = 0) -> None:
    store.save(StoredNote(
        build_operator_note_verdict(CASE, text, author=author), "case-1",
        datetime.now(timezone.utc) - timedelta(days=days)))


async def test_another_operators_notes_stay_where_they_are(store):
    _leave(store, "alice's", ALICE.recorded)
    async with (app := _app(Core(), store, operator_identity("bob"))).run_test() as pilot:
        await pilot.pause()
        assert (len(app.write_queue), _toasts(app)) == (0, [])
    assert _on_disk(store) == ["alice's"]


async def test_a_principals_notes_come_back_once_core_names_them(store):
    """With a token the operator is not known until core answers."""
    _leave(store, "hers", "alice-oncall")
    principal = operator_identity("alice-oncall", plaintext=True)
    async with (app := _app(Core(), store, operator_identity("operator"))).run_test() as pilot:
        await pilot.pause()
        assert len(app.write_queue) == 0
        app.operator_checked(OperatorCheck(principal, problem="no answer"))
        assert len(app.write_queue) == 0
        app.operator_checked(OperatorCheck(principal))
        assert len(app.write_queue) == 1
        app.operator_checked(OperatorCheck(principal))  # every 30 seconds
        await pilot.pause()
        assert (len(app.write_queue), len(_toasts(app))) == (1, 1)


async def test_the_operator_is_told_what_will_not_be_sent(store):
    for number in range(4):
        _leave(store, f"old {number}", ALICE.recorded, days=8 + number)
    (store.directory(ALICE.recorded) / "vrd-x.json").write_text("{")
    async with (app := _app(Core(), store)).run_test() as pilot:
        await pilot.pause()
        assert len(app.write_queue) == 0
        (dropped, unread) = _toasts(app)
        assert (dropped[0], unread[0]) == ("warning", "error")
        assert dropped[1].count("case-1: old") == 3
        assert "1 more" in dropped[1]
        assert "7 days" in dropped[1]
        assert str(store.directory(ALICE.recorded)) in unread[1]


async def test_the_operator_is_told_while_core_hangs(store, monkeypatch):
    """The app's own first read of core must not hold up what it has to say: a
    message is shown for 5 seconds from when it was sent, and then dropped."""
    given_up = asyncio.Event()

    async def hang(_monitor, _client):
        await asyncio.sleep(3)
        given_up.set()
        return []

    monkeypatch.setattr(EscalationMonitor, "poll", hang)
    _leave(store, "a note", ALICE.recorded)
    app = _app(Core(), store)
    async with app.run_test(notifications=True):
        while not app.screen.query(Toast) and not given_up.is_set():
            await asyncio.sleep(0.02)
        assert not given_up.is_set()


async def test_three_dropped_notes_are_all_named(store):
    for number in range(3):
        _leave(store, f"old {number}", ALICE.recorded, days=8)
    async with (app := _app(Core(), store)).run_test() as pilot:
        await pilot.pause()
        ((_, message),) = _toasts(app)
        assert (message.count("case-1: old"), "more" in message) == (3, False)


async def test_a_directory_that_cannot_be_read_does_not_stop_the_bench(store, tmp_path):
    store.directory(ALICE.recorded).parent.mkdir()
    store.directory(ALICE.recorded).write_text("a file where the directory goes")
    async with (app := _app(Core(), store)).run_test() as pilot:
        await pilot.pause()
        ((severity, message),) = _toasts(app)
        assert (severity, "NotADirectoryError" in message) == ("error", True)
