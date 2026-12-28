"""Tests for ``nthlayer_bench.widgets.track_record.TrackRecordPanel``."""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from textual.app import App, ComposeResult
from textual.widgets import Label, ListView, Static
from track_record_fixtures import NOW, ago

from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.track_record import (
    Decision,
    ProposalRecord,
    Range,
    TrackRecord,
    TrackRecordError,
)
from nthlayer_bench.widgets.track_record import MAX_ROWS, TrackRecordPanel

FETCH = "nthlayer_bench.widgets.track_record.fetch_track_record"


def _rejected(vid: str, minutes: int = 0, **fields) -> ProposalRecord:
    return ProposalRecord(**{
        "verdict_id": vid, "service": "payment-api", "action": "rollback", "confidence": 0.9,
        "created_at": ago(hours=1), "decision": Decision.REJECTED, "reviewer": "alice",
        "decided_at": ago(minutes=minutes), **fields})


def _record(*proposals: ProposalRecord, range_: Range = Range.DAY) -> TrackRecord:
    return TrackRecord(range=range_, proposals=proposals)


class _Harness(App):
    def __init__(self) -> None:
        super().__init__()
        self.panel = TrackRecordPanel(AsyncMock(), refresh_seconds=3600)
        self.selected: list[ProposalRecord] = []

    def compose(self) -> ComposeResult:
        yield self.panel

    def on_track_record_panel_proposal_selected(self, event) -> None:
        self.selected.append(event.proposal)


def _ids(panel: TrackRecordPanel) -> list[str]:
    return [row.proposal.verdict_id for row in panel.query_one("#rejected", ListView).children]


def _text(panel: TrackRecordPanel, selector: str) -> str:
    return str(panel.query_one(selector, Static).content)


async def test_the_list_holds_the_confident_rejected_and_nothing_else():
    record = _record(_rejected("old", 9), _rejected("new", 1), _rejected("unsure", confidence=0.2),
                     _rejected("approved", decision=Decision.APPROVED))
    app = _Harness()
    with patch(FETCH, new=AsyncMock(return_value=record)):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _ids(app.panel) == ["new", "old"]
            title = _text(app.panel, "#rejected-title")
            assert "(2)" in title and "0.70" in title and "Enter" in title
            assert _text(app.panel, "#body")


async def test_enter_selects_the_proposal_under_the_cursor():
    app = _Harness()
    with patch(FETCH, new=AsyncMock(return_value=_record(_rejected("a", 1), _rejected("b", 2)))):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            app.panel.query_one("#rejected").focus()
            await pilot.press("down", "enter")
            assert [p.verdict_id for p in app.selected] == ["b"]


async def test_a_refresh_keeps_the_cursor_on_its_proposal():
    fetch = AsyncMock(return_value=_record(_rejected("a", 1), _rejected("b", 2)))
    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            rejected = app.panel.query_one("#rejected", ListView)
            rejected.index = 1
            rows = list(rejected.children)
            await app.panel._refresh()
            assert list(rejected.children) == rows  # nothing changed: not rebuilt

            fetch.return_value = _record(_rejected("n", 0), _rejected("a", 1), _rejected("b", 2))
            await app.panel._refresh()
            assert (_ids(app.panel), rejected.index) == (["n", "a", "b"], 2)

            fetch.return_value = _record(_rejected("n", 0), _rejected("a", 1))
            await app.panel._refresh()
            assert rejected.index == 0  # its proposal left the range

            fetch.return_value = _record()
            await app.panel._refresh()
            assert _ids(app.panel) == []


@pytest.mark.parametrize(("failure", "said", "logged"), [
    (CoreUnreachableError({"error": "x"}), "Core unreachable", False),
    (TrackRecordError("get_verdicts failed"), "get_verdicts failed", False),
    (RuntimeError("bug"), "bug", True),
])
async def test_a_failed_refresh_says_so_and_keeps_the_last_counts(failure, said, logged, caplog):
    fetch = AsyncMock(return_value=_record(_rejected("a")))
    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            body = _text(app.panel, "#body")
            assert _text(app.panel, "#error") == ""

            fetch.side_effect = failure
            await app.panel._refresh()
            assert said in _text(app.panel, "#error")
            assert any(r.exc_info for r in caplog.records) is logged
            assert (_text(app.panel, "#body"), _ids(app.panel)) == (body, ["a"])

            fetch.side_effect = None
            await app.panel._refresh()
            assert _text(app.panel, "#error") == ""


async def test_next_range_reads_the_next_range_and_says_it_is_reading():
    release = asyncio.Event()
    release.set()
    asked: list[Range] = []

    async def fetch(_client, range_):
        asked.append(range_)
        await release.wait()
        return _record(range_=range_)

    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            release.clear()
            app.panel.next_range()
            await pilot.pause()
            assert Range.WEEK.label in _text(app.panel, "#status")
            release.set()
            await pilot.pause()
            await pilot.pause()
            assert _text(app.panel, "#status") == ""
            assert asked == [Range.DAY, Range.WEEK]


async def test_a_failed_read_no_longer_says_it_is_reading():
    fetch = AsyncMock(return_value=_record())
    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            fetch.side_effect = TrackRecordError("x")
            app.panel.next_range()
            assert _text(app.panel, "#status")
            await pilot.pause()
            await pilot.pause()
            assert (_text(app.panel, "#status"), bool(_text(app.panel, "#error"))) == ("", True)


async def test_it_reads_core_every_half_minute():
    app = _Harness()
    app.panel = TrackRecordPanel(AsyncMock())
    with patch(FETCH, new=AsyncMock(return_value=_record())), \
            patch.object(TrackRecordPanel, "set_interval") as set_interval:
        async with app.run_test() as pilot:
            await pilot.pause()
    assert [call.args[0] for call in set_interval.call_args_list] == [30.0]


async def test_a_range_picked_during_a_read_is_the_one_shown():
    """The read in flight holds the lock, so the pick's own refresh is dropped."""
    release = asyncio.Event()
    asked: list[Range] = []

    async def fetch(_client, range_):
        asked.append(range_)
        await release.wait()
        return _record(_rejected(range_.name), range_=range_)

    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            assert asked == [Range.DAY]
            app.panel.next_range()
            app.panel.next_range()
            await pilot.pause()
            with patch.object(app.panel, "_render_record", wraps=app.panel._render_record) as shown:
                release.set()
                await pilot.pause()
                await pilot.pause()
            assert asked == [Range.DAY, Range.ALL]
            assert [call.args[0].range for call in shown.call_args_list] == [Range.ALL]


@pytest.mark.parametrize("failure", [TrackRecordError("x"), RuntimeError("bug")])
async def test_a_range_picked_during_a_read_that_fails_is_still_read(failure):
    release = asyncio.Event()

    async def fetch(_client, range_):
        if range_ is Range.DAY:
            await release.wait()
            raise failure
        return _record(_rejected(range_.name), range_=range_)

    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            app.panel.next_range()
            release.set()
            await pilot.pause()
            await pilot.pause()
            assert (_ids(app.panel), _text(app.panel, "#error")) == (["WEEK"], "")


async def test_a_long_list_is_cut_to_the_last_rejected_and_says_so():
    rows = [_rejected(f"p{i}", i) for i in range(MAX_ROWS + 1)]
    fetch = AsyncMock(return_value=_record(*rows))
    app = _Harness()
    with patch(FETCH, new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _ids(app.panel) == [f"p{i}" for i in range(MAX_ROWS)]
            title = _text(app.panel, "#rejected-title")
            assert f"({MAX_ROWS + 1})" in title and f"last {MAX_ROWS} " in title

            fetch.return_value = _record(*rows[:MAX_ROWS])
            await app.panel._refresh()
            assert "last" not in _text(app.panel, "#rejected-title")


async def test_a_row_too_long_for_the_terminal_wraps():
    """The mark of a simulator is at its end."""
    long, short = _rejected("a", 1, service="s" * 40, reviewer="nthlayer-sim"), _rejected("b", 2)
    app = _Harness()
    with patch(FETCH, new=AsyncMock(return_value=_record(long, short))):
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await pilot.pause()
            heights = [label.size.height for label in app.panel.query("#rejected Label")]
            assert heights == [2, 1]


async def test_text_from_core_is_not_read_as_markup():
    hostile = "[/red][bold]x"
    app = _Harness()
    with patch(FETCH, new=AsyncMock(return_value=_record(_rejected("a", service=hostile, action=hostile)))):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert hostile in _text(app.panel, "#body")
            assert hostile in str(app.panel.query_one("#rejected Label", Label).content)
            assert NOW.strftime("%H:%M") in str(app.panel.query_one("#rejected Label", Label).content)
