"""An operator's note across a restart of the Bench [opensrm-09d3]: the real
app, client and files, against a core that is down, hangs or answers."""
from __future__ import annotations

import asyncio
import json
import threading
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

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
    """Answers the Bench's requests. ``note`` is how it answers a new note:

    - "stores", or "refuses" it with a 422;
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
        if self.note == "refuses":
            return 422, {"error": "verdict_invalid", "detail": {}, "envelope_version": None}
        if verdict["id"] not in self.stored:
            self.stored[verdict["id"]] = verdict
            return 201, {"id": verdict["id"]}
        if self.stored[verdict["id"]] == verdict:
            return 200, {"id": verdict["id"], "duplicate": True}
        return 409, {"error": "duplicate", "detail": {"id": verdict["id"]}}

    def read(self, path: str) -> object:
        return CASE if path == "/cases/case-1" else []

    async def __call__(self, request: httpx.Request) -> httpx.Response:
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


def _run_and_quit(server: _Server, store: NoteStore, use) -> None:
    """The Bench as the command runs it, but for the terminal: its own client
    and event loop, ``use(app)`` in place of the operator, then quit."""
    finished = []
    app = BenchApp(server.url, initial_case_id="case-1", identity=ALICE, note_store=store)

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


async def test_a_note_left_by_an_earlier_run_is_queued_and_announced(store):
    _leave(store, "a note", ALICE.recorded)
    async with (app := _app(Core(), store)).run_test() as pilot:
        await pilot.pause()
        assert len(app.write_queue) == 1
        assert [severity for severity, _ in _toasts(app)] == ["information"]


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
