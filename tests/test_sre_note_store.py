"""Unsent notes on disk [opensrm-09d3]: ``sre/note_store.py`` and the queue
that uses it."""
from __future__ import annotations

import json
import os
import shutil
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from nthlayer_common.api_client import APIResult, CoreAPIClient
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_bench.sre.note_store import LoadedNotes, NoteStore, StoredNote, default_state_dir
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict
from nthlayer_bench.sre.write_queue import WriteQueue

NOW = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
CASE = {"id": "case-1", "service": "fraud-detect", "underlying_verdict": "vrd-anchor"}


def _note(text: str = "looks like the deploy", *, author: str = "alice", age: timedelta = timedelta(0)):
    return StoredNote(build_operator_note_verdict(CASE, text, author=author), "case-1", NOW - age)


def _files(root: Path) -> list[Path]:
    return sorted(path for path in root.rglob("*") if path.is_file())


@pytest.fixture
def store(tmp_path) -> NoteStore:
    return NoteStore(tmp_path / "notes", "http://core:8000")


# ------------------------------------------------------------------ #
# The store                                                            #
# ------------------------------------------------------------------ #

def test_a_note_comes_back_as_it_was(store):
    """Core compares the content of a repeated id, so what is sent again must
    be what was sent."""
    note = _note('two\nlines, "quotes", ünïcode and a lone \ud800')
    store.save(note)
    (back,) = store.load("alice", NOW).notes
    assert to_dict(back.verdict) == to_dict(note.verdict)
    assert (back.case_id, back.enqueued_at) == ("case-1", NOW)


def test_the_notes_that_1_17_0_left_are_found(store, tmp_path):
    """Written by that release (fixtures/generate_stored_note.py)."""
    left = Path(__file__).parent / "fixtures" / "notes_1_17_0"
    shutil.copytree(left, tmp_path / "notes")
    (path,) = _files(tmp_path)
    (note,) = store.load("alice", NOW).notes
    assert (note.text, note.case_id, note.enqueued_at) == ("looks like the deploy", "case-1", NOW)
    # And that release finds what this one writes: a Bench may be downgraded.
    before = path.read_text()
    path.unlink()
    store.save(note)
    assert _files(tmp_path) == [path]
    assert path.read_text() == before
    store.remove(note.verdict)
    assert _files(tmp_path) == []


def test_notes_come_back_oldest_first(store):
    texts = ["third", "first", "second"]
    for text, hours in zip(texts, (1, 3, 2)):
        store.save(_note(text, age=timedelta(hours=hours)))
    loaded = store.load("alice", NOW)
    assert [n.verdict.judgment.reasoning for n in loaded.notes] == ["first", "second", "third"]


def test_a_note_is_for_its_own_core_and_author(store, tmp_path):
    store.save(_note())
    other_core = NoteStore(tmp_path / "notes", "http://core:8001")
    assert store.load("bob", NOW) == other_core.load("alice", NOW) == LoadedNotes()
    same_core = NoteStore(tmp_path / "notes", "http://core:8000/")
    assert len(same_core.load("alice", NOW).notes) == 1


def test_the_first_note_on_a_machine_makes_its_directories(tmp_path):
    store = NoteStore(tmp_path / "state" / "nthlayer-bench" / "notes", "http://core:8000")
    store.save(_note())
    assert len(store.load("alice", NOW).notes) == 1


# The last two: a note's author is stripped when the note is built.
@pytest.mark.parametrize("author", ["../../etc", "a/b", "x" * 300, "ünï", ".", " alice", "alice "])
def test_any_author_is_a_usable_directory(store, tmp_path, author):
    store.save(_note(author=author))
    (path,) = _files(tmp_path)
    assert path.parent.parent == tmp_path / "notes"
    assert len(store.load(author, NOW).notes) == 1


def test_only_the_owner_can_read_a_note(store, tmp_path):
    store.save(_note())
    (path,) = _files(tmp_path)
    modes = [stat.S_IMODE(p.stat().st_mode) for p in (path, path.parent, path.parent.parent)]
    assert modes == [0o600, 0o700, 0o700]


def test_a_note_saved_again_is_one_note(store, tmp_path):
    note = _note()
    store.save(note)
    store.save(note)
    assert len(_files(tmp_path)) == 1


def test_a_removed_note_is_gone_and_may_be_removed_again(store, tmp_path):
    note, other = _note(), _note()
    store.save(note)
    store.save(other)
    store.remove(note.verdict)
    store.remove(note.verdict)
    assert [n.verdict.id for n in store.load("alice", NOW).notes] == [other.verdict.id]


def test_a_note_appears_under_its_name_only_when_whole(store, monkeypatch):
    note = _note()
    whole = []

    def rename(source, target):
        whole.append((json.loads(Path(source).read_text())["verdict"], Path(target).name))

    monkeypatch.setattr("os.replace", rename)
    store.save(note)
    assert whole == [(to_dict(note.verdict), f"{note.verdict.id}.json")]


def test_a_failed_write_leaves_nothing_behind(store, tmp_path, monkeypatch):
    def full(*_args):
        raise OSError("disk full")

    monkeypatch.setattr("os.replace", full)
    with pytest.raises(OSError, match="disk full"):
        store.save(_note())
    assert _files(tmp_path) == []


def test_a_note_is_kept_for_the_days_given_and_no_longer(tmp_path):
    store = NoteStore(tmp_path, "http://core:8000", keep_days=2)
    kept = _note("kept", age=timedelta(days=2))
    old = _note("old", age=timedelta(days=2, seconds=1))
    store.save(kept)
    store.save(old)
    loaded = store.load("alice", NOW)
    assert [n.verdict.id for n in loaded.notes] == [kept.verdict.id]
    assert [n.verdict.id for n in loaded.expired] == [old.verdict.id]
    assert [path.stem for path in _files(tmp_path)] == [kept.verdict.id]
    assert store.load("alice", NOW).expired == []


def test_an_old_note_that_cannot_be_deleted_does_not_hold_up_the_rest(store, monkeypatch):
    store.save(_note("old", age=timedelta(days=8)))
    store.save(_note("new"))

    def refuse(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", refuse)
    loaded = store.load("alice", NOW)
    assert (len(loaded.notes), len(loaded.expired)) == (1, 1)


def _edit(data: dict, **changes) -> str:
    return json.dumps(data | changes)


@pytest.mark.parametrize("spoil", [
    lambda data: "",
    lambda data: json.dumps(data)[:-40],
    lambda data: "[]",
    lambda data: _edit(data, verdict=None),
    lambda data: _edit(data, verdict={**data["verdict"], "version": 2}),
    lambda data: _edit(data, verdict={**data["verdict"], "id": "vrd-another"}),
    lambda data: _edit(data, verdict={**data["verdict"], "metadata": {"custom": {"author": "bob"}}}),
    lambda data: _edit(data, verdict={**data["verdict"], "metadata": {}}),
    lambda data: _edit(data, verdict={
        **data["verdict"], "judgment": {**data["verdict"]["judgment"], "reasoning": None}}),
    lambda data: _edit(data, case_id=None),
    lambda data: _edit(data, enqueued_at="yesterday"),
    lambda data: _edit(data, enqueued_at="2026-12-30T12:00:00"),
    lambda data: _edit(data, enqueued_at=None),
])
def test_a_file_that_holds_no_note_is_reported_and_left(store, tmp_path, spoil):
    store.save(_note("spoilt"))
    (path,) = _files(tmp_path)
    spoilt = spoil(json.loads(path.read_text()))
    path.write_text(spoilt)
    store.save(_note("good"))
    loaded = store.load("alice", NOW)
    assert [n.verdict.judgment.reasoning for n in loaded.notes] == ["good"]
    assert (loaded.unreadable, loaded.expired) == ([path], [])
    assert path.read_text() == spoilt


def test_a_file_another_bench_removes_meanwhile_is_no_problem(store, monkeypatch):
    store.save(_note())
    read = NoteStore._read

    def gone(self, path):
        path.unlink()
        return read(self, path)

    monkeypatch.setattr(NoteStore, "_read", gone)
    assert store.load("alice", NOW) == LoadedNotes()


@pytest.mark.parametrize(("age", "left"), [(0, True), (86_400, True), (86_401, False)])
def test_a_half_written_file_is_no_note_and_goes_once_abandoned(store, age, left):
    """Another Bench may be writing it now; one over a day old was cut short."""
    store.save(_note())
    half = store.directory("alice") / "tmpabc.tmp"
    half.write_text("{")
    written = NOW.timestamp() - age
    os.utime(half, (written, written))
    loaded = store.load("alice", NOW)
    assert (len(loaded.notes), loaded.unreadable) == (1, [])
    assert half.exists() is left


def test_a_notes_age_is_when_it_was_queued_not_its_files(store, tmp_path):
    store.save(_note())
    (path,) = _files(tmp_path)
    os.utime(path, (0, 0))
    assert len(store.load("alice", NOW).notes) == 1
    assert path.exists()


def test_a_file_renamed_into_place_meanwhile_is_no_problem(store, monkeypatch):
    monkeypatch.setattr("os.listdir", lambda _path: ["tmpgone.tmp"])
    assert store.load("alice", NOW) == LoadedNotes()


@pytest.mark.parametrize(("environ", "expected"), [
    ({"XDG_STATE_HOME": "/state"}, "/state"),
    ({}, "/home/x/.local/state"),
    ({"XDG_STATE_HOME": ""}, "/home/x/.local/state"),
    ({"XDG_STATE_HOME": "relative"}, "/home/x/.local/state"),
])
def test_where_notes_are_kept(monkeypatch, environ, expected):
    monkeypatch.setattr(Path, "home", lambda: Path("/home/x"))
    assert default_state_dir(environ) == Path(expected) / "nthlayer-bench"


# ------------------------------------------------------------------ #
# The queue on top of it                                               #
# ------------------------------------------------------------------ #

def _core(*answers: tuple[int, bool]) -> AsyncMock:
    client = AsyncMock(spec=CoreAPIClient)
    client.submit_verdict.side_effect = [
        APIResult(ok=ok, status_code=status, error="" if ok else "no") for status, ok in answers]
    return client


def _verdict(text: str = "a note"):
    return build_operator_note_verdict(CASE, text, author="alice")


def _restored(store: NoteStore) -> list[str]:
    """What the next Bench would queue."""
    queue = WriteQueue(store)
    queue.restore("alice")
    return [item.verdict.id for item in queue.pending()]


def test_a_queued_note_is_in_the_next_queue(store):
    verdict = _verdict()
    before = datetime.now(timezone.utc)
    WriteQueue(store).enqueue(verdict, "case-1")
    queue = WriteQueue(store)
    found = queue.restore("alice")
    (item,) = queue.pending()
    assert [note.verdict.id for note in found.notes] == [item.verdict.id] == [verdict.id]
    assert item.case_id == "case-1"
    assert before <= item.enqueued_at <= datetime.now(timezone.utc)
    assert (item.last_error, item.store_error, queue.store_error) == ("", "", "")


@pytest.mark.parametrize(("answer", "left"), [
    ((201, True), 0), ((200, True), 0), ((409, False), 0),
    ((500, False), 1), ((422, False), 1), ((0, False), 1),
])
async def test_a_note_leaves_the_disk_when_core_has_it(store, answer, left):
    queue = WriteQueue(store)
    queue.enqueue(_verdict(), "case-1")
    await queue.drain(_core(answer))
    assert len(queue) == len(_restored(store)) == left


async def test_each_note_leaves_the_disk_as_soon_as_core_has_it(store):
    """Not at the end of the pass: the operator may quit in the middle."""
    queue = WriteQueue(store)
    first, second = _verdict("first"), _verdict("second")
    queue.enqueue(first, "case-1")
    queue.enqueue(second, "case-1")
    seen = []

    async def submit(_verdict):
        seen.append(_restored(store))
        return APIResult(ok=True, status_code=201)

    client = AsyncMock(spec=CoreAPIClient)
    client.submit_verdict = submit
    await queue.drain(client)
    assert seen == [[first.id, second.id], [second.id]]
    assert _restored(store) == []


def test_restoring_twice_queues_a_note_once(store):
    queue = WriteQueue(store)
    for text in ("first", "second", "third"):
        queue.enqueue(_verdict(text), "case-1")
    assert queue.restore("alice").notes == []
    assert len(queue) == 3


def test_a_queued_note_is_not_given_up_for_its_age(store):
    """The operator may be renamed, and named back, a week into an outage."""
    queue = WriteQueue(store)
    queued, held = _verdict("queued"), _verdict("held")
    queue.enqueue(queued, "case-1")
    queue.hold(held, "case-1")
    store.keep_days = -1  # both are too old
    assert queue.restore("alice") == LoadedNotes()
    store.keep_days = 7
    assert _restored(store) == [queued.id, held.id]


def test_a_held_note_on_disk_is_not_written_again(store, monkeypatch):
    """Were that to fail, the panel would call a note on disk lost."""
    queue = WriteQueue(store)
    verdict = _verdict()
    queue.hold(verdict, "case-1")

    def full(_self, _note):
        raise OSError("disk full")

    monkeypatch.setattr(NoteStore, "save", full)
    queue.enqueue(verdict, "case-1")
    assert (len(queue), queue.store_error) == (1, "")
    assert _restored(store) == [verdict.id]


def test_a_held_note_is_on_disk_but_not_queued(store):
    queue = WriteQueue(store)
    verdict = _verdict()
    queue.hold(verdict, "case-1")
    assert len(queue) == 0
    assert _restored(store) == [verdict.id]
    # The panel is sending it: a drain would send it too, and keep it when
    # core refuses it and the panel gives it back to the operator.
    assert queue.restore("alice").notes == []
    assert len(queue) == 0


def test_a_released_note_is_gone(store):
    queue = WriteQueue(store)
    verdict = _verdict()
    queue.hold(verdict, "case-1")
    queue.release(verdict)
    assert _restored(store) == []


def test_a_held_note_that_was_queued_is_not_released(store):
    queue = WriteQueue(store)
    verdict = _verdict()
    queue.hold(verdict, "case-1")
    queue.enqueue(verdict, "case-1")
    queue.release(verdict)
    assert len(queue) == 1
    assert _restored(store) == [verdict.id]


async def test_a_note_the_disk_refused_is_queued_and_says_so(store, tmp_path, caplog):
    (tmp_path / "notes").write_text("a file where the directory goes")
    queue = WriteQueue(store)
    verdict = _verdict()
    queue.hold(verdict, "case-1")
    queue.enqueue(verdict, "case-1")
    assert len(queue) == 1
    assert queue.store_error == "File exists"
    caplog.clear()
    await queue.drain(_core((0, False)))
    assert queue.store_error == "File exists"
    assert not [r for r in caplog.records if "note_not_stored" in r.message]  # said once

    (tmp_path / "notes").unlink()
    await queue.drain(_core((0, False)))
    assert queue.store_error == ""
    assert _restored(store) == [verdict.id]


async def test_a_directory_that_cannot_be_written_is_logged_once(store, monkeypatch, caplog):
    """The error names the temporary file, which has another name each time."""
    names = iter("abc")

    def denied(**_kwargs):
        raise PermissionError(13, "Permission denied", f"/notes/tmp{next(names)}.tmp")

    monkeypatch.setattr("tempfile.mkstemp", denied)
    queue = WriteQueue(store)
    queue.enqueue(_verdict(), "case-1")
    await queue.drain(_core((0, False)))
    await queue.drain(_core((0, False)))
    assert next(names, None) is None  # it did try each time
    logged = [r.getMessage() for r in caplog.records if "note_not_stored" in r.message]
    assert len(logged) == 1
    assert "/notes/tmpa.tmp" in logged[0]
    assert queue.store_error == "Permission denied"


def test_any_failure_to_store_leaves_the_note_queued(store, monkeypatch):
    def fail(_self, _note):
        raise ValueError("no such thing")

    monkeypatch.setattr(NoteStore, "save", fail)
    queue = WriteQueue(store)
    queue.enqueue(_verdict(), "case-1")
    assert (len(queue), "no such thing" in queue.store_error) == (1, True)


def test_a_note_with_nowhere_to_go_says_so():
    queue = WriteQueue(no_store_reason="no home directory")
    queue.enqueue(_verdict(), "case-1")
    assert queue.store_error == "no home directory"


async def test_every_note_the_disk_refused_is_stored_when_it_can_be(store, tmp_path):
    """Core being down stops a pass at the first note, not the saving."""
    (tmp_path / "notes").write_text("a file where the directory goes")
    queue = WriteQueue(store)
    ids = []
    for text in ("first", "second"):
        ids.append((verdict := _verdict(text)).id)
        queue.enqueue(verdict, "case-1")
    (tmp_path / "notes").unlink()
    await queue.drain(_core((0, False)))
    assert _restored(store) == ids


def test_the_note_not_on_disk_may_be_any(store, tmp_path):
    queue = WriteQueue(store)
    queue.enqueue(_verdict("stored"), "case-1")
    queue.pending()[0].last_error = "core unreachable"
    (tmp_path / "notes").rename(tmp_path / "away")
    (tmp_path / "notes").write_text("")
    queue.enqueue(_verdict("not stored"), "case-1")
    assert queue.store_error == "File exists"


async def test_a_file_that_cannot_be_removed_does_not_keep_the_note(store, monkeypatch):
    queue = WriteQueue(store)
    queue.enqueue(_verdict(), "case-1")

    def refuse(_self, _verdict):
        raise PermissionError("read-only")

    monkeypatch.setattr(NoteStore, "remove", refuse)
    result = await queue.drain(_core((201, True)))
    assert (result.submitted, len(queue)) == (1, 0)


async def test_without_a_store_the_queue_is_in_memory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    queue = WriteQueue()
    assert queue.restore("alice") == LoadedNotes()
    queue.hold(_verdict(), "case-1")
    queue.enqueue(_verdict(), "case-1")
    await queue.drain(_core((201, True)))
    assert (len(queue), queue.store_error, _files(tmp_path)) == (0, "", [])
