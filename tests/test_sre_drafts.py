"""Notes core did not take, kept for the operator [opensrm-2fq3t]:
``sre/drafts.py``."""
from __future__ import annotations

import json
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from nthlayer_bench.sre.drafts import Draft, Drafts, DraftStore


def _draft(text: str = "looks like the deploy", *, case_id="case-1", author="alice", days: float = 0):
    return Draft(case_id, author, text, datetime.now(timezone.utc) - timedelta(days=days))


@pytest.fixture
def store(tmp_path) -> DraftStore:
    return DraftStore(tmp_path / "drafts", "http://core:8000")


def _offered(drafts: Drafts, case_id: str, authors: list[str]) -> list[Draft]:
    found, error = drafts.of_case(case_id, authors)
    assert error == ""
    return found


def _next_run(store: DraftStore, case_id="case-1", author="alice") -> list[Draft]:
    return _offered(Drafts(store), case_id, [author])


def test_a_draft_is_in_the_next_run_as_it_was(store):
    draft = _draft('two\nlines, "quotes", ünïcode and a lone \ud800')
    Drafts(store).keep(draft)
    assert _next_run(store) == [draft]


def test_drafts_are_for_their_own_case_and_author_oldest_first(store):
    drafts = Drafts(store)
    for draft in (_draft("second", days=1), _draft("first", days=2), _draft("third"),
                  _draft("other case", case_id="case-2"), _draft("other author", author="bob")):
        drafts.keep(draft)
    for asked in (drafts, Drafts(store)):
        assert [d.text for d in _offered(asked, "case-1", ["alice"])] == ["first", "second", "third"]
        assert [d.text for d in _offered(asked, "case-2", ["alice"])] == ["other case"]
        assert [d.text for d in _offered(asked, "case-1", ["bob"])] == ["other author"]
        assert [d.text for d in _offered(asked, "case-1", ["alice", "bob", "alice"])] == [
            "first", "second", "third", "other author"]
        assert _offered(asked, "case-1", []) == []


def test_a_draft_kept_again_is_one_draft_with_its_last_text(store):
    drafts, draft = Drafts(store), _draft("before")
    drafts.keep(draft)
    draft.text = "after"
    drafts.keep(draft)
    assert [d.text for d in _next_run(store)] == ["after"]


def test_a_discarded_draft_is_gone_and_may_be_discarded_again(store, tmp_path):
    drafts, draft = Drafts(store), _draft()
    drafts.keep(draft)
    assert drafts.discard(draft) == ""
    assert drafts.discard(draft) == ""
    assert _offered(drafts, "case-1", ["alice"]) == _next_run(store) == []
    assert list(tmp_path.rglob("*.json")) == []


def test_a_draft_kept_after_it_was_discarded_is_back(store):
    """Off the disk while it is sent, as a queued note is there instead."""
    drafts, draft = Drafts(store), _draft()
    drafts.discard(draft)
    drafts.keep(draft)
    assert _offered(drafts, "case-1", ["alice"]) == _next_run(store) == [draft]


def test_a_draft_being_sent_is_not_offered_meanwhile(store):
    drafts, draft = Drafts(store), _draft(days=8)
    drafts.keep(draft)
    drafts.sending.add(draft.id)
    assert _offered(drafts, "case-1", ["alice"]) == []
    found = drafts.restore("alice")
    assert (found.notes, found.expired) == ([], [])
    drafts.sending.discard(draft.id)
    assert _offered(drafts, "case-1", ["alice"]) == [draft]


@pytest.mark.parametrize("had_to_do", [
    lambda drafts, mine: [drafts.keep(draft) for draft in mine],
    lambda drafts, mine: [drafts.discard(draft) for draft in mine],
    lambda drafts, mine: _offered(drafts, "case-1", ["alice"]),
    lambda drafts, mine: drafts.restore("alice"),
])
def test_a_draft_is_news_from_an_earlier_run_once(store, had_to_do):
    """Nor is one the operator has before them given up for its age."""
    mine, drafts = [_draft("one"), _draft("two"), _draft("three")], Drafts(store)
    for draft in mine:
        store.save(draft)
    had_to_do(drafts, mine)
    for draft in mine:
        draft.written_at -= timedelta(days=8)
        store.save(draft)
    found = drafts.restore("alice")
    assert (found.notes, found.expired) == ([], [])


def test_only_the_owner_can_read_a_draft(store, tmp_path):
    Drafts(store).keep(_draft())
    modes = {stat.S_IMODE(path.stat().st_mode) for path in tmp_path.rglob("*")}
    assert modes == {0o700, 0o600}


@pytest.mark.parametrize("given", [None, "no home directory"])
def test_without_a_store_drafts_last_as_long_as_the_run(given, caplog):
    drafts = Drafts(no_store_reason=given) if given else Drafts()
    draft = _draft()
    drafts.keep(draft)
    assert _offered(drafts, "case-1", ["alice"]) == [draft]
    assert draft.store_error == (given or "")
    assert drafts.restore("alice").notes == []
    more = [_draft("more"), _draft("and more")]
    for other in more:
        drafts.keep(other)
    assert _offered(drafts, "case-1", ["alice"]) == [draft, *more]
    for other in more:
        drafts.discard(other)
    drafts.discard(draft)
    assert _offered(drafts, "case-1", ["alice"]) == []
    assert caplog.records == []


def test_a_draft_the_disk_refused_lasts_as_long_as_the_run(store, tmp_path, caplog):
    drafts, draft = Drafts(store), _draft("before")
    drafts.keep(draft)
    root = tmp_path / "drafts"
    root.rename(tmp_path / "away")
    root.write_text("a file where the directory goes")
    draft.text = "after"
    for _ in range(3):  # each key the operator types
        drafts.keep(draft)
    assert draft.store_error in ("Not a directory", "File exists")  # and no path
    assert [r.getMessage().split()[0] for r in caplog.records] == ["draft_not_stored"]

    root.unlink()
    (tmp_path / "away").rename(root)
    # The file has the text from before.
    assert [d.text for d in _offered(drafts, "case-1", ["alice"])] == ["after"]
    drafts.keep(draft)
    assert draft.store_error == ""
    assert [d.text for d in _offered(drafts, "case-1", ["alice"])] == ["after"]
    assert [d.text for d in _next_run(store)] == ["after"]
    store.remove(draft)  # by another Bench
    assert _offered(drafts, "case-1", ["alice"]) == []


def test_any_failure_to_store_keeps_the_draft(store, monkeypatch):
    def no(_draft):
        raise ValueError("no")

    monkeypatch.setattr(store, "save", no)
    drafts, draft = Drafts(store), _draft()
    drafts.keep(draft)
    assert _offered(drafts, "case-1", ["alice"]) == [draft]
    assert "ValueError" in draft.store_error


def test_a_draft_whose_file_stays_is_not_offered_again_in_this_run(store, monkeypatch):
    drafts, draft = Drafts(store), _draft(days=8)
    drafts.keep(draft)

    def no(*_args, **_kwargs):
        raise PermissionError("read-only")

    monkeypatch.setattr(Path, "unlink", no)
    assert "PermissionError" in drafts.discard(draft)
    assert _offered(drafts, "case-1", ["alice"]) == []
    found = drafts.restore("alice")
    assert (found.notes, found.expired) == ([], [])


def test_opening_a_case_gives_up_no_draft_but_a_start_does(tmp_path):
    """Only a start tells the operator what it gave up."""
    store = DraftStore(tmp_path, "http://core:8000", keep_days=3)
    old = [_draft("oldest", days=5), _draft("old", days=3.1)]
    new = [_draft("new", days=2.9), _draft("newest")]
    for draft in old + new:
        Drafts(store).keep(draft)
    assert _next_run(store) == old + new
    found = Drafts(store).restore("alice")
    assert (found.notes, found.expired) == (new, old)
    assert _next_run(store) == new


@pytest.mark.parametrize("spoil", [
    lambda data: data.pop("text"),
    lambda data: data.update(text=["a"]),
    lambda data: data.update(case_id=1),
    lambda data: data.update(id="another"),
    lambda data: data.update(id=None),
    lambda data: data.update(author="bob"),
    lambda data: data.update(author=None),
    lambda data: data.update(written_at="2026-12-30T10:00:00"),
    lambda data: data.update(written_at="yesterday"),
])
def test_a_file_that_holds_no_draft_is_reported_and_left(store, tmp_path, spoil):
    drafts, good = Drafts(store), _draft("good")
    drafts.keep(good)
    bad = _draft("bad")
    drafts.keep(bad)
    path = store.directory("alice") / f"{bad.id}.json"
    data = json.loads(path.read_text())
    spoil(data)
    path.write_text(json.dumps(data))
    assert _next_run(store) == [good]
    found = Drafts(store).restore("alice")
    assert (found.notes, found.unreadable) == ([good], [path])
    assert path.exists()


def test_only_a_draft_that_has_a_file_can_fail_to_be_deleted(store, monkeypatch):
    never, kept, found = _draft("never"), _draft("kept"), _draft("found")
    Drafts(store).keep(found)
    drafts = Drafts(store)
    assert _offered(drafts, "case-1", ["alice"]) == [found]
    drafts.keep(kept)

    def no(_draft):
        raise PermissionError("read-only")

    with monkeypatch.context() as patch:
        patch.setattr(store, "remove", no)
        assert drafts.discard(never) == ""
        # Tried again: a note is off the disk while it is sent, and after.
        assert all(drafts.discard(draft) for draft in (kept, kept, found))
    assert [drafts.discard(draft) for draft in (kept, found)] == ["", ""]
    assert _next_run(store) == []


def test_a_directory_that_cannot_be_read_hides_no_other_draft(store, tmp_path):
    drafts = Drafts(store)
    drafts.keep(_draft("bob's", author="bob"))
    store.directory("alice").write_text("a file where the directory goes")
    drafts.keep(_draft("alice's"))
    for authors in (["alice", "bob"], ["bob", "alice"]):
        found, error = drafts.of_case("case-1", authors)
        assert sorted(draft.text for draft in found) == ["alice's", "bob's"]
        assert "NotADirectoryError" in error
    with pytest.raises(OSError):
        Drafts(store).restore("alice")
