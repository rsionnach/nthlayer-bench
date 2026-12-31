"""An operator's note across a restart of the Bench [opensrm-09d3], and across
leaving its case [opensrm-2fq3t]: the real app, client and files, against a core
that is down, hangs, refuses or stores it."""
from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import httpx
import pytest
from core_auth import ANSWERS
from nthlayer_common.api_client import CoreAPIClient
from terminal_keys import at_once
from textual.widgets._toast import Toast

from nthlayer_bench.app import BenchApp
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.sre.drafts import Draft, DraftStore
from nthlayer_bench.sre.escalation import EscalationMonitor
from nthlayer_bench.sre.note_store import NoteStore, StoredNote
from nthlayer_bench.sre.operator_check import OperatorCheck
from nthlayer_bench.sre.operator_identity import operator_identity
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.widgets.reasoning_capture import ReasoningCapturePanel

CASE = {"id": "case-1", "service": "fraud-detect", "underlying_verdict": "vrd-anchor",
        "state": "pending", "priority": "P1", "created_at": "2026-12-30T10:00:00+00:00"}
ALICE = operator_identity("alice")


# As core itself answered a note that the Bench built (core_auth.py).
_REFUSAL = {
    note: (ANSWERS[name]["status"], json.loads(ANSWERS[name]["body"]))
    for note, name in (("refuses", "note_by_reader"), ("expired", "note_by_unknown_token"))
}


class Core:
    """Answers the Bench's requests. ``note`` is how it answers a new note:

    - "stores", or "refuses" it: the operator's token may only read;
    - "expired": it no longer knows the token, and refuses all else too;
    - "down": the connection fails (in the app's own loop only);
    - "silent", "stores in silence": no answer (on a ``_Server`` only).
    """

    def __init__(self) -> None:
        self.note = "stores"
        self.stored: dict[str, dict] = {}
        self.sent: list[str] = []  # ids, stored or not

    def take(self, verdict: dict) -> tuple[int, dict]:
        """As nthlayer-core 5.7.0 answers POST /verdicts (server.py,
        post_verdict, and _conflict_response for the 409)."""
        self.sent.append(verdict["id"])
        if self.note in _REFUSAL:
            return _REFUSAL[self.note]
        if verdict["id"] not in self.stored:
            self.stored[verdict["id"]] = verdict
            return 201, {"id": verdict["id"]}
        if self.stored[verdict["id"]] == verdict:
            return 200, {"id": verdict["id"], "duplicate": True}
        return 409, {"error": "duplicate", "detail": {"id": verdict["id"]}}

    def read(self, path: str) -> object:
        return CASE if path == "/cases/case-1" else []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" and self.note == "expired":
            status, body = _REFUSAL["expired"]
            return httpx.Response(status, json=body)
        if request.method != "POST":
            return httpx.Response(200, json=self.read(request.url.path))
        if self.note == "down":
            raise httpx.ConnectError("refused", request=request)
        status, body = self.take(json.loads(request.content))
        return httpx.Response(status, json=body)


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


class _Server:
    """A ``Core`` on a port of its own, which keeps the port while it is down."""

    def __init__(self, core: Core) -> None:
        self.core = core
        self.port = 0
        # Set to let go of the notes it was told not to answer.
        self.over = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        core, over = self.core, self.over

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:
                self._answer(200, core.read(self.path))

            def do_POST(self) -> None:
                verdict = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if core.note == "silent":
                    core.sent.append(verdict["id"])
                else:
                    status, body = core.take(verdict)
                if core.note in ("silent", "stores in silence"):
                    over.wait(30)
                    return
                self._answer(status, body)

            def _answer(self, status: int, body: object) -> None:
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *_args) -> None:
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", self.port), Handler)
        self._server.daemon_threads = True
        self.port = self._server.server_port
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def stop(self) -> None:
        self._server.shutdown()
        self._server.server_close()


@pytest.fixture
def server():
    server = _Server(Core())
    server.start()
    yield server
    server.over.set()
    server.stop()


def _run_and_quit(server: _Server, store: NoteStore, use, drafts: DraftStore | None = None) -> None:
    """The Bench as the command runs it, but for the terminal: its own client
    and event loop, ``use(app)`` in place of the operator, then quit."""
    finished = []
    app = BenchApp(server.url, initial_case_id="case-1", identity=ALICE, note_store=store,
                   draft_store=drafts)

    async def operate(_pilot) -> None:
        await asyncio.wait_for(use(app), 20)
        finished.append(True)
        app.exit()

    app.run(headless=True, auto_pilot=operate)
    assert finished


async def _until(condition) -> None:
    while not condition():
        await asyncio.sleep(0.01)


@pytest.mark.parametrize("quit_while", ["refused", "silent", "stores in silence"])
def test_a_note_being_sent_when_the_bench_quits_reaches_core_once(
    tmp_path, monkeypatch, server, quit_while
):
    """Quitting closes the client, then cancels what still runs. The request
    in flight fails on the first ("silent"); the client waiting to try a
    connection again ("refused") meets the second."""
    monkeypatch.setattr("nthlayer_bench.app.WRITE_QUEUE_DRAIN_SECONDS", 0.05)
    core, store = server.core, NoteStore(tmp_path / "notes", server.url)

    async def note_then_quit(app: BenchApp) -> None:
        await _until(lambda: app.screen.query(ReasoningCapturePanel))
        panel = app.screen.query_one(ReasoningCapturePanel)
        await _until(lambda: panel._cached_case)
        if quit_while == "refused":
            server.stop()
        core.note = quit_while
        panel._note_input.value = "looks like the deploy"
        await panel._note_input.action_submit()
        await _until(lambda: panel._submit_in_flight if quit_while == "refused" else core.sent)
        await asyncio.sleep(0.1)
        assert panel._submit_in_flight
        assert len(app.write_queue) == 0
        # A Bench killed now leaves it so: on disk under the id core was sent.
        (held,) = store.load(ALICE.recorded, datetime.now(timezone.utc)).notes
        assert core.sent == ([] if quit_while == "refused" else [held.verdict.id])

    _run_and_quit(server, store, note_then_quit)
    (note,) = store.load(ALICE.recorded, datetime.now(timezone.utc)).notes
    assert core.sent == ([] if quit_while == "refused" else [note.verdict.id])
    if quit_while == "refused":
        server.start()
    core.note = "stores"
    first = len(core.sent)

    async def wait_for_it(app: BenchApp) -> None:
        # By the app's own timer: nothing here asks for it.
        await _until(lambda: len(core.sent) > first and not len(app.write_queue))

    _run_and_quit(server, store, wait_for_it)
    assert set(core.sent) == {note.verdict.id}
    ((_, verdict),) = core.stored.items()
    assert verdict["judgment"]["reasoning"] == "looks like the deploy"
    assert verdict["metadata"]["custom"]["author"] == ALICE.recorded
    assert verdict["parent_ids"] == ["vrd-anchor"]
    assert _on_disk(store) == []


def test_a_note_sent_in_the_same_read_as_the_quit_is_kept(tmp_path, server):
    """Textual runs Ctrl+Q ahead of an Enter that is still on its way up
    [opensrm-5b6eg]."""
    store = NoteStore(tmp_path / "notes", server.url)

    async def note_and_quit(app: BenchApp) -> None:
        await _until(lambda: app.screen.query(ReasoningCapturePanel))
        panel = app.screen.query_one(ReasoningCapturePanel)
        await _until(lambda: panel._cached_case)
        server.core.note = "silent"
        panel._note_input.focus()
        await _until(lambda: app.focused is panel._note_input)
        at_once(app, "o", "k", "enter", "ctrl+q")
        await _until(lambda: app._exit)

    _run_and_quit(server, store, note_and_quit)
    (note,) = store.load(ALICE.recorded, datetime.now(timezone.utc)).notes
    assert note.verdict.judgment.reasoning == "ok"


async def test_a_note_left_by_an_earlier_run_is_queued_and_announced(store):
    _leave(store, "a note", ALICE.recorded)
    async with (app := _app(Core(), store)).run_test() as pilot:
        await pilot.pause()
        assert len(app.write_queue) == 1
        ((severity, message),) = _toasts(app)
        assert (severity, message.endswith(": 1.")) == ("information", True)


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
    app = _app(core, None, no_store_reason="no home directory")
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


@pytest.mark.parametrize("days", [0, 400])
async def test_other_notes_stay_where_they_are(store, tmp_path, days):
    """Another operator's, or for another core: even one too old to send is
    for its own operator to be told of."""
    _leave(store, "alice's", ALICE.recorded, days=days)
    bob = operator_identity("bob")
    _leave(NoteStore(tmp_path / "notes", "http://core:9000"), "elsewhere", bob.recorded, days=days)
    before = sorted(tmp_path.rglob("*.json"))
    assert len(before) == 2
    async with (app := _app(Core(), store, bob)).run_test() as pilot:
        await pilot.pause()
        assert (len(app.write_queue), _toasts(app)) == (0, [])
    assert sorted(tmp_path.rglob("*.json")) == before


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
        assert str(store.directory(ALICE.recorded) / "vrd-x.json") in unread[1]
        # Their text is shown nowhere else: time to read it.
        assert {n.timeout for n in app._notifications} == {60}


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


# ------------------------------------------------------------------ #
# A note core refused is the operator's to send or discard             #
# ------------------------------------------------------------------ #

@pytest.fixture
def drafts(tmp_path) -> DraftStore:
    return DraftStore(tmp_path / "drafts", "http://core:8000")


def _kept(drafts: DraftStore, author: str = ALICE.recorded) -> list[str]:
    return [d.text for d in drafts.read(author, datetime.now(timezone.utc)).notes]


def _put_away(drafts: DraftStore, text: str, *, case_id="case-1", author=ALICE.recorded, days=0.0):
    drafts.save(Draft(case_id, author, text, datetime.now(timezone.utc) - timedelta(days=days)))


def _said(app: BenchApp) -> list[tuple[str, str]]:
    return [(n.severity, n.message) for n in app._notifications if n.title == "Notes not saved"]


async def _reopen(app: BenchApp, pilot) -> ReasoningCapturePanel:
    app.pop_screen()
    await pilot.pause()
    await app.push_screen(CaseDetailScreen(app.client, "case-1"))
    await pilot.pause()
    panel = app.screen.query_one(ReasoningCapturePanel)
    await panel._refresh()
    await pilot.pause()
    return panel


@pytest.mark.parametrize("stored", [True, False])
@pytest.mark.parametrize("edit", [None, "looks like the deploy, not the load"])
@pytest.mark.parametrize("answer", ["refuses", "expired"])
async def test_a_refused_note_waits_for_its_case_to_be_opened(store, drafts, stored, edit, answer):
    core = Core()
    app = _app(core, store, draft_store=drafts if stored else None)
    async with _case_open(app) as (pilot, panel):
        core.note = answer
        await _send(pilot, panel, "looks like the deploy")
        await pilot.pause()
        if edit:
            panel._draft.written_at -= timedelta(days=6)
            panel._note_input.value = edit
            await pilot.pause()
            # Kept for days from the edit.
            assert datetime.now(timezone.utc) - panel._draft.written_at < timedelta(seconds=9)
        kept = edit or "looks like the deploy"
        assert _kept(drafts) == ([kept] if stored else [])

        panel = await _reopen(app, pilot)
        assert panel._note_input.value == kept
        # Given back, not sent.
        assert (len(core.sent), len(app.write_queue)) == (1, 0)

        core.note = "stores"
        await panel._note_input.action_submit()
        await pilot.pause()
        await pilot.pause()
        assert [v["judgment"]["reasoning"] for v in core.stored.values()] == [kept]
        assert (panel._note_input.value, _kept(drafts), _on_disk(store)) == ("", [], [])
        assert (await _reopen(app, pilot))._note_input.value == ""


@pytest.mark.parametrize(("keys", "text"), [
    (["z"], "a notez"),
    (["backspace"], "a not"),
    (["home", "z"], "za note"),
])
async def test_the_first_key_does_not_replace_a_note_given_back(store, drafts, keys, text):
    """Textual selects what an input holds when it gets the focus."""
    _put_away(drafts, "a note")
    async with _case_open(app := _app(Core(), store, draft_store=drafts)) as (pilot, panel):
        await pilot.press("tab")
        assert app.focused is panel._note_input
        await pilot.press(*keys)
        await pilot.pause()
        assert (panel._note_input.value, _kept(drafts)) == (text, [text])


async def test_a_refused_note_emptied_from_the_input_is_gone_for_good(store, drafts):
    core = Core()
    core.note = "refuses"
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        panel._note_input.value = ""
        await pilot.pause()
        assert _kept(drafts) == []
        # What is typed next is not that note.
        panel._note_input.value = "something else"
        await pilot.pause()
        assert _kept(drafts) == []
        assert (await _reopen(app, pilot))._note_input.value == ""


@pytest.mark.parametrize("empty", ["", "  "])
async def test_enter_in_an_empty_input_brings_back_the_oldest(store, drafts, empty):
    for days, text in ((3, "first"), (2, "second"), (1, "third")):
        _put_away(drafts, text, days=days)
    core = Core()
    async with _case_open(_app(core, store, draft_store=drafts)) as (pilot, panel):
        note = panel._note_input
        assert note.value == "first"
        note.value = empty  # discards the first only
        await pilot.pause()
        assert (note.value, _kept(drafts)) == (empty, ["second", "third"])
        await note.action_submit()
        await pilot.pause()
        assert (note.value, note.cursor_position) == ("second", len("second"))
        assert (core.sent, _kept(drafts)) == ([], ["second", "third"])
        core.note = "refuses"
        await note.action_submit()
        await pilot.pause()
        await pilot.pause()
        assert sorted(_kept(drafts)) == ["second", "third"]


@pytest.mark.parametrize(("answer", "left"), [("stores", ["other"]), ("refuses", ["other", "same"])])
async def test_a_note_said_again_is_one_note(store, drafts, answer, left):
    for days, text in ((4, "first"), (3, "same"), (2, "other"), (1, "same")):
        _put_away(drafts, text, days=days)
    core = Core()
    core.note = answer
    async with _case_open(_app(core, store, draft_store=drafts)) as (pilot, panel):
        panel._note_input.value = ""
        await pilot.pause()
        await _send(pilot, panel, "same")
        await pilot.pause()
        assert (panel._note_input.value, _kept(drafts)) == (left[-1], left)


@pytest.mark.parametrize("typed", ["something else", ""])
@pytest.mark.parametrize("answer", ["stores", "refuses"])
async def test_typing_while_a_draft_is_sent_does_not_change_it(store, drafts, typed, answer):
    core, go = Core(), asyncio.Event()
    core.note = answer

    async def slow(request):
        if request.method == "POST":
            await go.wait()
        return await core(request)

    _put_away(drafts, "a note")
    async with _case_open(_app(slow, store, draft_store=drafts)) as (pilot, panel):
        await panel._note_input.action_submit()
        await pilot.pause()
        panel._note_input.value = typed
        await pilot.pause()
        go.set()
        while panel._submit_in_flight:
            await pilot.pause()
        await pilot.pause()
        assert _kept(drafts) == (["a note"] if answer == "refuses" else [])
        assert panel._note_input.value == (typed or ("a note" if answer == "refuses" else ""))


async def test_an_input_emptied_just_now_is_not_overlooked(store, drafts):
    """An answer can come before the panel is told that the input changed."""
    for days, text in ((3, "first"), (2, "second"), (1, "third")):
        _put_away(drafts, text, days=days)
    async with _case_open(_app(Core(), store, draft_store=drafts)) as (pilot, panel):
        error, status = panel.query_one("#error"), panel.query_one("#status")
        panel._note_input.value = ""
        panel._restore_unsaved(error)
        await pilot.pause()
        assert (panel._note_input.value, _kept(drafts)) == ("second", ["second", "third"])
        panel._note_input.value = ""
        panel._submit_failed("refused", Draft("case-1", ALICE.recorded, "a note"), error, status)
        await pilot.pause()
        assert (panel._note_input.value, _kept(drafts)) == ("a note", ["third", "a note"])
        # The input is another draft's, though it says the same.
        panel._submit_failed("refused", Draft("case-1", ALICE.recorded, "a note"), error, status)
        panel._note_input.value = ""
        await pilot.pause()
        assert _kept(drafts) == ["third", "a note"]
        assert [draft.text for draft in panel._unsaved] == ["third", "a note"]


async def test_a_note_is_on_disk_once_while_it_is_sent(store, drafts, monkeypatch):
    """As a note to send once it can be built, or as a draft before."""
    core, seen = Core(), []

    async def look(request):
        if request.method == "POST":
            seen.append((_on_disk(store), _kept(drafts)))
        return await core(request)

    _put_away(drafts, "a note")
    async with _case_open(_app(look, store, draft_store=drafts)) as (pilot, panel):
        await panel._note_input.action_submit()
        await pilot.pause()
        await pilot.pause()
        panel._cached_case = None
        await _send(pilot, panel, "too early")
        await pilot.pause()
        assert seen == [(["a note"], []), ([], ["too early"])]
        assert (_on_disk(store), _kept(drafts), len(core.stored)) == ([], [], 2)
        # Not on disk to be sent: then it stays as a draft until core has it.
        monkeypatch.setattr(store, "save", Mock(side_effect=OSError(28, "No space left")))
        await _send(pilot, panel, "disk full")
        await pilot.pause()
        assert seen[2:] == [([], ["disk full"])]
        assert (_kept(drafts), len(core.stored)) == ([], 3)


@pytest.mark.parametrize(("built", "disk_full"), [(True, False), (False, False), (True, True)])
async def test_a_case_closed_while_its_note_is_refused_says_so(
    store, drafts, monkeypatch, built, disk_full
):
    """``built``: on disk meanwhile as a note to send, else as a draft."""
    core, answer = Core(), asyncio.Event()
    core.note = "refuses"

    async def slow(request):
        if request.method == "POST":
            await answer.wait()
        return await core(request)

    async with _case_open(app := _app(slow, store, draft_store=drafts)) as (pilot, panel):
        if not built:
            panel._cached_case = None
        await _send(pilot, panel, "a note")
        assert (len(_on_disk(store)), len(_kept(drafts))) == (int(built), int(not built))
        again = await _reopen(app, pilot)
        # Still being sent: not to be sent a second time from here.
        assert (again._note_input.value, _said(app)) == ("", [])
        if disk_full:
            monkeypatch.setattr(drafts, "save", Mock(side_effect=OSError(28, "No space left")))
        answer.set()
        while panel._submit_in_flight:
            await pilot.pause()
        ((severity, message),) = _said(app)
        assert (severity, "case-1" in message) == ("error", True)
        assert _kept(drafts) == ([] if disk_full else ["a note"])
        assert ("No space left" in message) == disk_full
        assert (await _reopen(app, pilot))._note_input.value == "a note"
        assert len(_said(app)) == 1


async def test_a_refusal_the_operator_sees_is_not_announced(store, drafts):
    core = Core()
    core.note = "refuses"
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        assert _said(app) == []


@pytest.mark.parametrize("disk_full", [False, True])
async def test_a_queued_note_is_no_draft(store, drafts, monkeypatch, disk_full):
    _put_away(drafts, "a note", days=1)
    _put_away(drafts, "another")
    if disk_full:
        monkeypatch.setattr(store, "save", Mock(side_effect=OSError(28, "No space left")))
    core = Core()
    core.note = "down"
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        await panel._note_input.action_submit()
        await pilot.pause()
        await pilot.pause()
        assert (len(app.write_queue), _kept(drafts)) == (1, ["another"])
        assert _on_disk(store) == ([] if disk_full else ["a note"])
        assert panel._note_input.value == "another"
        assert (await _reopen(app, pilot))._note_input.value == "another"


async def test_the_operator_is_told_which_cases_have_a_note(store, drafts):
    for number, days in ((3, 4), (1, 3), (1, 2)):
        _put_away(drafts, "x", case_id=f"case-{number}", days=days)
    async with (app := _app(Core(), store, draft_store=drafts)).run_test() as pilot:
        await pilot.pause()
        ((severity, message),) = _said(app)
        assert (severity, message.endswith("case-3, case-1")) == ("warning", True)
        assert _toasts(app) == []
    for number in range(4, 6):
        _put_away(drafts, "x", case_id=f"case-{number}")
    async with (app := _app(Core(), store, draft_store=drafts)).run_test() as pilot:
        await pilot.pause()
        ((_, message),) = _said(app)
        assert message.count("case-") == 3
        assert message.endswith("and 1 more")


async def test_the_operator_is_told_which_drafts_were_given_up(store, tmp_path):
    drafts = DraftStore(tmp_path / "drafts", "http://core:8000", keep_days=2)
    _put_away(drafts, "old one", case_id="case-7", days=3)
    async with (app := _app(Core(), store, draft_store=drafts)).run_test() as pilot:
        await pilot.pause()
        ((severity, message),) = _said(app)
        assert severity == "warning"
        assert "2 days" in message and "case-7: old one" in message
    assert _kept(drafts) == []


async def test_drafts_that_cannot_be_read_do_not_stop_the_bench(store, drafts, tmp_path):
    (tmp_path / "drafts").mkdir()
    drafts.directory(ALICE.recorded).write_text("a file where the directory goes")
    async with _case_open(app := _app(Core(), store, draft_store=drafts)) as (pilot, panel):
        assert [severity for severity, _ in _said(app)] == ["error", "error"]  # start, case
        await panel._refresh()  # every 5 seconds
        await pilot.pause()
        assert len(_said(app)) == 2


async def test_a_principals_drafts_come_back_once_core_names_them(store, drafts):
    for days, text in ((3, "hers"), (2, "second"), (1, "third")):
        _put_away(drafts, text, author="alice-oncall", days=days)
    principal = operator_identity("alice-oncall", plaintext=True)
    app = _app(Core(), store, operator_identity("operator"), draft_store=drafts)
    async with _case_open(app) as (pilot, panel):
        assert (panel._note_input.value, _said(app)) == ("", [])
        app.operator_checked(OperatorCheck(principal))
        await panel._refresh()
        await pilot.pause()
        assert (panel._note_input.value, len(_said(app))) == ("hers", 1)
        panel._note_input.value = "hers, edited"
        await pilot.pause()
        # Core authenticates another operator for a while.
        for operator in (ALICE, principal):
            app.operator_checked(OperatorCheck(operator))
            await panel._refresh()
        assert panel._note_input.value == "hers, edited"
        assert [draft.text for draft in panel._unsaved] == ["second", "third"]


async def test_a_draft_written_before_core_named_the_operator_comes_back(store, drafts):
    """It is under the name they gave, and core is up now: with a token, no case
    is ever opened under that name again."""
    named, principal = operator_identity("alice"), operator_identity("alice-oncall", plaintext=True)
    _put_away(drafts, "written while core was down", author=named.recorded, days=1)
    _put_away(drafts, "written later", author=principal.recorded)
    _put_away(drafts, "not hers", author=operator_identity("bob").recorded)
    async with (app := _app(Core(), store, named, draft_store=drafts)).run_test() as pilot:
        await pilot.pause()
        app.operator_checked(OperatorCheck(principal))
        await app.push_screen(CaseDetailScreen(app.client, "case-1"))
        await pilot.pause()
        panel = app.screen.query_one(ReasoningCapturePanel)
        await panel._refresh()
        assert panel._note_input.value == "written while core was down"
        assert [draft.text for draft in panel._unsaved] == ["written later"]


async def test_only_what_an_earlier_run_left_is_announced(store, drafts):
    core = Core()
    core.note = "refuses"
    _put_away(drafts, "from an earlier run", case_id="case-2")
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        await _send(pilot, panel, "from this run")
        await pilot.pause()
        for operator in ("bob", "alice"):  # core authenticates another for a while
            app.operator_checked(OperatorCheck(operator_identity(operator)))
        await pilot.pause()
        ((_, message),) = _said(app)
        assert message.endswith(": case-2")


async def test_a_key_typed_right_after_enter_is_not_sent(store, drafts):
    """Typed once the panel has the Enter, but before the note went out."""
    _put_away(drafts, "a note")
    core = Core()
    async with _case_open(_app(core, store, draft_store=drafts)) as (pilot, panel):
        note = panel._note_input
        note.value = "a note, edited"
        await note.action_submit()
        note.value = "a note, edited!"
        await pilot.pause()
        await pilot.pause()
        assert [v["judgment"]["reasoning"] for v in core.stored.values()] == ["a note, edited"]
        # The rest is typed text like any other.
        assert (note.value, _kept(drafts), panel._draft) == ("a note, edited!", [], None)


async def test_a_key_that_comes_with_enter_is_not_sent(store, drafts):
    core = Core()
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        panel._note_input.focus()
        await pilot.pause()
        at_once(app, "h", "i", "j", "backspace", "enter", "x")
        await pilot.pause()
        await pilot.pause()
        assert [v["judgment"]["reasoning"] for v in core.stored.values()] == ["hi"]
        assert (panel._note_input.value, _kept(drafts)) == ("hix", [])


async def test_a_draft_never_replaces_what_is_being_typed(store, drafts):
    app = _app(Core(), store, operator_identity("operator"), draft_store=drafts)
    async with _case_open(app) as (pilot, panel):
        panel._note_input.value = "typing"
        _put_away(drafts, "earlier", author=ALICE.recorded)
        app.operator_checked(OperatorCheck(ALICE))
        await panel._refresh()
        await pilot.pause()
        assert panel._note_input.value == "typing"
        assert "earlier" in str(panel.query_one("#error").content)
        await panel._note_input.action_submit()
        await pilot.pause()
        await pilot.pause()
        assert panel._note_input.value == "earlier"


@pytest.mark.parametrize("why", ["disk", "home"])
async def test_a_draft_that_would_not_survive_quitting_says_so(store, drafts, tmp_path, why):
    (tmp_path / "drafts").write_text("a file where the directory goes")
    core = Core()
    core.note = "refuses"
    options = {"draft_store": drafts} if why == "disk" else {"no_store_reason": "no home"}
    async with _case_open(app := _app(core, store, **options)) as (pilot, panel):
        await _send(pilot, panel, "a note")
        await pilot.pause()
        lost = panel._draft.store_error
        assert lost and lost in str(panel.query_one("#error").content)
        # Kept for as long as the Bench runs all the same.
        panel = await _reopen(app, pilot)
        assert panel._note_input.value == "a note"
        assert lost in str(panel.query_one("#error").content)


async def test_an_edit_the_disk_refuses_says_so_at_once(store, drafts, monkeypatch):
    """Not with the next refresh, which a core that hangs holds up."""
    _put_away(drafts, "a note")
    async with _case_open(_app(Core(), store, draft_store=drafts)) as (pilot, panel):
        def error() -> str:
            return str(panel.query_one("#error").content)

        save = drafts.save
        monkeypatch.setattr(drafts, "save", Mock(side_effect=OSError(28, "No space left")))
        panel._note_input.value = "a note, edited"
        await pilot.pause()
        assert "No space left" in error() and "not saved" in error().splitlines()[0]
        panel._render_error("Core unreachable")
        panel._note_input.value = "a note, edited again"
        await pilot.pause()
        assert "Core unreachable" in error()  # typing does not wipe it
        monkeypatch.setattr(drafts, "save", save)
        panel._note_input.value = "a note, edited once more"
        await pilot.pause()
        assert "No space left" not in error()


async def test_emptying_the_input_leaves_what_a_refresh_said(store, drafts):
    async with _case_open(_app(Core(), store, draft_store=drafts)) as (pilot, panel):
        panel._render_error("Core unreachable")
        for value in ("typing", ""):
            panel._note_input.value = value
            await pilot.pause()
        assert "Core unreachable" in str(panel.query_one("#error").content)


async def test_an_open_case_takes_no_draft_from_another_bench(store, drafts):
    """It is in that Bench's input, to be sent from there."""
    async with _case_open(app := _app(Core(), store, draft_store=drafts)) as (pilot, panel):
        _put_away(drafts, "being edited elsewhere")
        await panel._refresh()
        await pilot.pause()
        assert (panel._note_input.value, panel._unsaved) == ("", [])
        assert (await _reopen(app, pilot))._note_input.value == "being edited elsewhere"


async def test_drafts_that_could_not_be_read_once_come_back(store, drafts, monkeypatch):
    _put_away(drafts, "a note")
    read = drafts.read
    monkeypatch.setattr(drafts, "read", Mock(side_effect=OSError(5, "Input/output error")))
    async with _case_open(app := _app(Core(), store, draft_store=drafts)) as (pilot, panel):
        await panel._refresh()
        await pilot.pause()
        assert panel._note_input.value == ""
        said = len(_said(app))
        monkeypatch.setattr(drafts, "read", read)
        await panel._refresh()
        await pilot.pause()
        assert (panel._note_input.value, len(_said(app))) == ("a note", said)
        panel._note_input.value = ""
        await pilot.pause()
        await panel._refresh()
        assert (panel._note_input.value, _kept(drafts)) == ("", [])


async def test_a_broken_directory_discards_nothing_and_adds_no_warning(store, drafts, tmp_path):
    (tmp_path / "drafts").write_text("a file where the directory goes")
    core = Core()
    async with _case_open(app := _app(core, store, draft_store=drafts)) as (pilot, panel):
        said = _said(app)
        await _send(pilot, panel, "an ordinary note")  # never a draft
        await pilot.pause()
        assert (len(core.stored), _said(app)) == (1, said)

        core.note = "refuses"
        for text in ("first", "second"):
            app.drafts.keep(Draft("case-1", ALICE.recorded, text))
        panel = await _reopen(app, pilot)
        assert panel._note_input.value == "first"
        panel._note_input.value = ""
        await pilot.pause()
        await panel._refresh()
        await pilot.pause()
        # Not filled again by itself, under a Backspace that is still held.
        assert panel._note_input.value == ""
        assert [draft.text for draft in panel._unsaved] == ["second"]


@pytest.mark.parametrize("sent", [True, False])
async def test_a_draft_that_cannot_be_deleted_is_announced_once(store, drafts, monkeypatch, sent):
    """The next Bench will offer it again."""
    _put_away(drafts, "a note")
    async with _case_open(app := _app(Core(), store, draft_store=drafts)) as (pilot, panel):
        before = len(_said(app))
        monkeypatch.setattr(drafts, "remove", Mock(side_effect=PermissionError(13, "Permission denied")))
        if sent:
            await panel._note_input.action_submit()
        else:
            panel._note_input.value = ""
        await pilot.pause()
        await pilot.pause()
        ((severity, message),) = _said(app)[before:]
        assert (severity, "case-1" in message, "PermissionError" in message) == ("warning", True, True)
        assert panel._note_input.value == ""


def test_a_note_written_before_the_case_was_read_survives_quitting(tmp_path, server):
    """It cannot be built yet, so there is nothing to queue. The next Bench
    gives it back, and sends it only when the operator does."""
    core = server.core
    store, drafts = (kind(tmp_path / name, server.url)
                     for kind, name in ((NoteStore, "notes"), (DraftStore, "drafts")))
    server.stop()

    async def note_then_quit(app: BenchApp) -> None:
        await _until(lambda: app.screen.query(ReasoningCapturePanel))
        panel = app.screen.query_one(ReasoningCapturePanel)
        await _until(lambda: panel.is_mounted)
        panel._note_input.value = "looks like the deploy"
        await panel._note_input.action_submit()
        await _until(lambda: panel._submit_in_flight)
        await asyncio.sleep(0.1)
        assert panel._submit_in_flight and panel._cached_case is None

    _run_and_quit(server, store, note_then_quit, drafts)
    assert (_on_disk(store), _kept(drafts)) == ([], ["looks like the deploy"])
    server.start()

    async def look_then_send(app: BenchApp) -> None:
        await _until(lambda: app.screen.query(ReasoningCapturePanel))
        panel = app.screen.query_one(ReasoningCapturePanel)
        await _until(lambda: panel._cached_case)
        assert (panel._note_input.value, core.sent) == ("looks like the deploy", [])
        await panel._note_input.action_submit()
        await _until(lambda: core.stored and not panel._submit_in_flight)

    _run_and_quit(server, store, look_then_send, drafts)
    assert [v["judgment"]["reasoning"] for v in core.stored.values()] == ["looks like the deploy"]
    assert (_on_disk(store), _kept(drafts)) == ([], [])
