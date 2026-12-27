"""Tests for ``nthlayer_bench.widgets.case_bench.CaseBenchPanel``."""
from __future__ import annotations

import asyncio
import unicodedata
from unittest.mock import AsyncMock, patch

import pytest
from textual.app import App, ComposeResult
from textual.screen import Screen
from textual.widgets import Label, ListView, Static

from nthlayer_bench.app import BenchApp, ConnectionStatus
from nthlayer_bench.sre.case_bench import (
    CaseBenchError,
    CaseBenchView,
    CaseSummary,
    CoreUnreachableError,
)
from nthlayer_bench.widgets.case_bench import CaseBenchPanel, CaseRow, PriorityHeader


class _Harness(App):
    def __init__(self, panel: CaseBenchPanel) -> None:
        super().__init__()
        self._panel = panel
        self.last_selection: CaseSummary | None = None

    def compose(self) -> ComposeResult:
        yield self._panel

    def on_case_bench_panel_case_selected(
        self, event: CaseBenchPanel.CaseSelected
    ) -> None:
        self.last_selection = event.summary


def _summary(case_id: str, *, priority: str = "P1", age: int = 5) -> CaseSummary:
    return CaseSummary(
        case_id=case_id,
        priority=priority,
        service="fraud-detect",
        state="pending",
        created_at="2026-04-30T10:00:00Z",
        age_minutes=age,
        briefing="",
    )


def _view(*summaries: CaseSummary) -> CaseBenchView:
    cases_by_priority: dict[str, list[CaseSummary]] = {}
    for s in summaries:
        cases_by_priority.setdefault(s.priority, []).append(s)
    ordered = [p for p in ("P0", "P1", "P2", "P3") if p in cases_by_priority]
    flat = [s for p in ordered for s in cases_by_priority[p]]
    return CaseBenchView(
        ordered_priorities=ordered,
        cases_by_priority=cases_by_priority,
        flat=flat,
    )


def _rows(panel: CaseBenchPanel) -> list[str]:
    """The list as the operator reads it: header priorities and case ids."""
    return [
        child.priority if isinstance(child, PriorityHeader) else child.summary.case_id
        for child in panel.query_one("#case-list", ListView).children
    ]


def _highlighted(panel: CaseBenchPanel) -> str | None:
    """The case id (or header priority) under the cursor."""
    index = panel.query_one("#case-list", ListView).index
    return None if index is None else _rows(panel)[index]


# ------------------------------------------------------------------ #
# Rendering                                                            #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_priority_counts_in_status_line():
    """Status line summarises each bucket's count so the operator sees
    the queue shape at a glance."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    view = _view(_summary("c-p0", priority="P0"), _summary("c-p1", priority="P1"))
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=view),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            status = str(panel.query_one("#status", Static).content)
            assert "P0: 1" in status
            assert "P1: 1" in status


@pytest.mark.asyncio
async def test_widget_renders_no_active_cases_for_empty_view():
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=CaseBenchView()),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            status = str(panel.query_one("#status", Static).content)
            assert status == "No active cases."


@pytest.mark.asyncio
async def test_widget_populates_listview_with_headers_and_rows():
    """ListView gets one row per priority header + one row per case
    so cursor navigation flows naturally through the queue."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    view = _view(
        _summary("c-p0-a", priority="P0"),
        _summary("c-p1-a", priority="P1"),
        _summary("c-p1-b", priority="P1"),
    )
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=view),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _rows(panel) == ["P0", "c-p0-a", "P1", "c-p1-a", "c-p1-b"]


# ------------------------------------------------------------------ #
# Error states                                                         #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_core_unreachable():
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=CoreUnreachableError({"detail": "x"})),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            err = str(panel.query_one("#error", Static).content)
            status = str(panel.query_one("#status", Static).content)
            assert "unreachable" in err.lower()
            assert status == ""  # cleared on error


@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_case_bench_error():
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=CaseBenchError("server explosion")),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            err = str(panel.query_one("#error", Static).content)
            assert "Bench unavailable" in err
            assert "server explosion" in err


# ------------------------------------------------------------------ #
# Selection → CaseSelected message                                     #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_selection_posts_case_selected_message():
    """Operator picks a case row → CaseBenchPanel posts CaseSelected
    carrying the full summary so the host screen can push case-detail
    without re-fetching."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    summary = _summary("c-target")
    view = _view(summary)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=view),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)

            list_view.index = _rows(panel).index("c-target")
            list_view.action_select_cursor()
            await pilot.pause()
            await pilot.pause()

            assert app.last_selection is not None
            assert app.last_selection.case_id == "c-target"


@pytest.mark.asyncio
async def test_selection_on_priority_header_does_not_post_message():
    """Priority headers are interleaved into the ListView for layout but
    are not selectable cases. Selecting one must not post a CaseSelected
    (which would later confuse the host screen's push logic)."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    view = _view(_summary("c-1", priority="P1"))
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=view),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)

            list_view.index = _rows(panel).index("P1")
            list_view.action_select_cursor()
            await pilot.pause()
            await pilot.pause()

            assert app.last_selection is None


# ------------------------------------------------------------------ #
# Lifecycle                                                            #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_selection_on_empty_listview_does_not_crash():
    """Pressing enter on an empty queue must not crash and must not post
    a CaseSelected. Textual's Selected event isn't fired for an empty
    list, but pin the contract so a future ListView change can't silently
    introduce a NoneType crash."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=CaseBenchView()),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            list_view.action_select_cursor()
            await pilot.pause()

            assert app.last_selection is None


# ------------------------------------------------------------------ #
# Defensive projection paths                                           #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_shows_a_case_with_a_blank_id():
    """A case with a missing/blank id still gets its row."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    blank = CaseSummary(
        case_id="",
        priority="P1",
        service="unknown",
        state="pending",
        created_at="",
        age_minutes=None,
        briefing="",
    )
    view = _view(blank)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=view),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _rows(panel) == ["P1", ""]


@pytest.mark.asyncio
async def test_widget_skips_reentrant_refresh_when_previous_in_flight():
    panel = CaseBenchPanel(AsyncMock())
    gate = asyncio.Event()
    call_count = {"n": 0}

    async def slow_do_refresh():
        call_count["n"] += 1
        await gate.wait()

    panel._do_refresh = slow_do_refresh  # type: ignore[method-assign]

    first = asyncio.create_task(panel._refresh())
    await asyncio.sleep(0)
    await panel._refresh()
    assert call_count["n"] == 1
    gate.set()
    await first
    assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_widget_unmount_stops_refresh_timer():
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=CaseBenchView()),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            assert panel._timer is not None
            await panel.remove()
            await pilot.pause()
            assert panel._timer is None


# ------------------------------------------------------------------ #
# Any case id core accepts [opensrm-9t7p]                              #
# ------------------------------------------------------------------ #

# Core's POST /cases takes any non-blank string as the id and keeps it exactly
# as sent (nthlayer-core server.py post_case, _missing_strings), so these are
# all ids the queue can return. Textual's widget ids allow far less.
HOSTILE_IDS = [
    "case-svc.v2",
    "case:svc:1",
    "team/svc",
    "1case",
    "case 1",
    " case",
    "case\nsecond line",
    "caso-ñ-ケース",
    "[red]case[/red]",
    "case[/red]",  # parsed as markup, this one raises
    "#case?x=1",
    "esc\x1b]0;title\x07\x1b[2J",
    "c1\x9b2J",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("case_id", HOSTILE_IDS)
async def test_any_id_core_accepts_is_listed_and_selectable(case_id):
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=_view(_summary(case_id), _summary("c-plain"))),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _rows(panel) == ["P1", case_id, "c-plain"]
            # The id is kept as sent, but must not drive the terminal.
            label = panel.query(CaseRow).first().query_one(Label)
            assert label._render_markup is False
            shown = str(label.content)
            assert not any(unicodedata.category(char) == "Cc" for char in shown)
            list_view = panel.query_one("#case-list", ListView)
            list_view.index = 1
            list_view.action_select_cursor()
            await pilot.pause()
            assert app.last_selection is not None
            assert app.last_selection.case_id == case_id


@pytest.mark.asyncio
async def test_ids_that_differ_only_in_punctuation_stay_separate_cases():
    """A sanitised widget id would fold these three into one."""
    panel = CaseBenchPanel(AsyncMock())
    app = _Harness(panel)
    ids = ["svc.v2", "svc:v2", "svc-v2"]
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=_view(*(_summary(i) for i in ids))),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert _rows(panel) == ["P1", *ids]


# ------------------------------------------------------------------ #
# A refresh that fails unexpectedly [opensrm-9t7p]                     #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_an_unexpected_refresh_error_is_shown_and_the_next_refresh_recovers(caplog):
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    fetch = AsyncMock(side_effect=[RuntimeError("boom\x1b[2J" + "x" * 5000), _view(_summary("c-1"))])
    with patch("nthlayer_bench.widgets.case_bench.fetch_case_bench", new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            error = str(panel.query_one("#error", Static).content)
            # The only place the cause shows: a default run has no log.
            assert "boom" in error
            assert "\x1b" not in error
            assert len(error) < 300  # a whole payload would push the list away
            (record,) = [r for r in caplog.records if r.levelname == "ERROR"]
            assert record.exc_info[0] is RuntimeError
            await panel._refresh()
            assert str(panel.query_one("#error", Static).content) == ""
            assert _rows(panel) == ["P1", "c-1"]


@pytest.mark.asyncio
async def test_a_render_that_fails_midway_is_repaired_by_the_next_refresh():
    """The rows left on screen, not a memory of the last view, decide whether
    the list needs rebuilding."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    before = _view(_summary("c-1"), _summary("c-2"))
    after = _view(_summary("c-0"), _summary("c-1"), _summary("c-2"))
    fetch = AsyncMock(side_effect=[before, after, after])
    with patch("nthlayer_bench.widgets.case_bench.fetch_case_bench", new=fetch):
        async with app.run_test() as pilot:
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            list_view.index = _rows(panel).index("c-2")
            batching = []

            def fail(_rows):
                batching.append(app._batch_count > 0)
                raise RuntimeError("boom")

            with patch.object(list_view, "extend", side_effect=fail):
                await panel._refresh()
            # The emptied list is never painted.
            assert batching == [True]
            assert str(panel.query_one("#error", Static).content) != ""
            await panel._refresh()
            assert _rows(panel) == ["P1", "c-0", "c-1", "c-2"]
            assert _highlighted(panel) == "c-2"
            assert str(panel.query_one("#error", Static).content) == ""


@pytest.mark.asyncio
async def test_a_panel_that_closes_during_a_refresh_does_not_raise():
    """The operator leaves while core is answering: the panel's widgets are
    gone when the answer arrives, the error line included."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    fetching, answer = asyncio.Event(), asyncio.Event()

    async def slow_fetch(_client):
        fetching.set()
        await answer.wait()
        return _view(_summary("c-1"))

    async with app.run_test() as pilot:
        with patch(
            "nthlayer_bench.widgets.case_bench.fetch_case_bench",
            new=AsyncMock(return_value=CaseBenchView()),
        ):
            await pilot.pause()
        with patch("nthlayer_bench.widgets.case_bench.fetch_case_bench", new=slow_fetch):
            refresh = asyncio.create_task(panel._refresh())
            await fetching.wait()
            await panel.remove()
            assert not panel.query("#error")
            answer.set()
            await refresh


# ------------------------------------------------------------------ #
# The cursor survives a refresh [opensrm-8545]                         #
# ------------------------------------------------------------------ #

async def _refresh_with_cursor(first: CaseBenchView, cursor: str | None, second: CaseBenchView):
    """Show *first*, put the cursor on *cursor*, refresh to *second*.

    Returns (what the cursor is on, the rows, were the row widgets kept).
    """
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[first, second]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            if cursor is not None:
                list_view.index = _rows(panel).index(cursor)
            await pilot.pause()
            old = list(list_view.children)
            await panel._refresh()
            await pilot.pause()
            assert str(panel.query_one("#error", Static).content) == ""
            marked = [i for i, c in enumerate(list_view.children) if c.highlighted]
            assert marked == ([] if list_view.index is None else [list_view.index])
            return _highlighted(panel), _rows(panel), list(list_view.children) == old


@pytest.mark.asyncio
async def test_cursor_stays_when_nothing_changed():
    view = _view(_summary("a"), _summary("b"), _summary("c"))
    assert await _refresh_with_cursor(view, "b", view) == ("b", ["P1", "a", "b", "c"], True)


@pytest.mark.asyncio
async def test_unchanged_cases_are_updated_in_place():
    """The same cases with new details: the rows stay, their cases do not."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    newer = _summary("a", age=6)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[_view(_summary("a", age=5)), _view(newer)]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            row = panel.query_one(CaseRow)
            label = row.query_one(Label)
            shown = label.content
            await panel._refresh()
            assert panel.query_one(CaseRow) is row
            assert row.summary is newer
            assert label.content != shown


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("second", "expected"),
    [
        # A more urgent case arrives above the cursor.
        ([("new", "P0"), ("a", "P1"), ("b", "P1"), ("c", "P1")], "b"),
        # A case above the cursor is resolved.
        ([("b", "P1"), ("c", "P1")], "b"),
        # The highlighted case changes priority, so it moves.
        ([("b", "P0"), ("a", "P1"), ("c", "P1")], "b"),
        # The highlighted case is resolved: the cursor keeps its place in the
        # list, which now holds the next case.
        ([("a", "P1"), ("c", "P1")], "c"),
        # Its place now holds the next priority's header: the case under it.
        ([("a", "P1"), ("d", "P2")], "d"),
        # It was the last one left at that depth: the end of the list.
        ([("a", "P1")], "a"),
        # The queue empties.
        ([], None),
    ],
)
async def test_cursor_follows_its_case_when_the_queue_changes(second, expected):
    first = _view(_summary("a"), _summary("b"), _summary("c"))
    then = _view(*(_summary(i, priority=p) for i, p in second))
    cursor, rows, _ = await _refresh_with_cursor(first, "b", then)
    assert cursor == expected
    assert [r for r in rows if r not in ("P0", "P1", "P2")] == [i for i, _ in second]


@pytest.mark.asyncio
async def test_cursor_stays_on_a_priority_header():
    first = _view(_summary("a"))
    second = _view(_summary("new", priority="P0"), _summary("a"))
    cursor, rows, _ = await _refresh_with_cursor(first, "P1", second)
    assert (cursor, rows) == ("P1", ["P0", "new", "P1", "a"])


@pytest.mark.asyncio
async def test_a_refresh_highlights_nothing_when_nothing_was_highlighted():
    second = _view(_summary("a"), _summary("b"))
    cursor, _, _ = await _refresh_with_cursor(_view(_summary("a")), None, second)
    assert cursor is None


async def _settle(pilot) -> None:
    """Wait for a rebuild's layout and the two steps of the scroll after it."""
    for _ in range(4):
        await pilot.pause()


@pytest.mark.asyncio
async def test_the_first_load_leaves_the_scroll_alone():
    """Nothing is highlighted yet. A scroll back to the top, queued here, would
    land after the operator's first key press and undo it."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    with (
        patch(
            "nthlayer_bench.widgets.case_bench.fetch_case_bench",
            new=AsyncMock(return_value=_view(_summary("a"))),
        ),
        patch("nthlayer_bench.widgets.case_bench._restore_scroll") as restore,
    ):
        async with app.run_test() as pilot:
            await _settle(pilot)
            assert _rows(panel) == ["P1", "a"]
            restore.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("covered", [False, True], ids=["queue", "case-open"])
@pytest.mark.parametrize(
    ("cases", "cursor", "arriving"),
    [(20, 19, 1), (80, 79, 1), (80, 40, 40), (80, 0, 40)],
)
async def test_cursor_row_stays_on_screen_when_a_scrolled_list_grows(
    cases, cursor, arriving, covered
):
    """More rows than the terminal shows, and more urgent cases arrive above,
    also while an open case covers the queue (it polls on underneath)."""
    old = [_summary(f"c{i:03}") for i in range(cases)]
    new = [_summary(f"n{i:03}", priority="P0") for i in range(arriving)]
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[_view(*old), _view(*new, *old)]),
    ):
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            list_view.index = _rows(panel).index(f"c{cursor:03}")
            await pilot.pause()
            assert list_view.max_scroll_y > 0
            assert list_view.region.contains_region(list_view.highlighted_child.region)
            if covered:
                await app.push_screen(Screen())
            await panel._refresh()
            await pilot.pause()
            if covered:
                await app.pop_screen()
            await _settle(pilot)
            assert _highlighted(panel) == f"c{cursor:03}"
            assert list_view.region.contains_region(list_view.highlighted_child.region)


@pytest.mark.asyncio
async def test_a_layout_from_before_the_rebuild_does_not_settle_the_scroll():
    """The screen is laid out while core is answering. The refresh holds the
    panel's message loop, so a deferred callback would run after the rebuild."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    views = [_view(_summary("a")), _view(_summary("a"), _summary("b"))]

    async def fetch(_client):
        app.screen.screen_layout_refresh_signal.publish(app.screen)
        return views.pop(0)

    with patch("nthlayer_bench.widgets.case_bench.fetch_case_bench", new=fetch):
        async with app.run_test() as pilot:
            await _settle(pilot)
            panel.query_one("#case-list", ListView).index = 1
            await _settle(pilot)
            with app.batch_update():  # holds the next layout back
                panel.call_later(panel._refresh)  # as the timer does
                async with asyncio.timeout(10):
                    while _rows(panel) != ["P1", "a", "b"]:
                        await asyncio.sleep(0.01)
                await asyncio.sleep(0.1)
                assert panel._scroll_owed is not None
            await _settle(pilot)
            assert panel._scroll_owed is None


@pytest.mark.asyncio
@pytest.mark.parametrize("arriving", [1, 30, 40])
async def test_cursor_row_is_on_screen_when_the_operator_closes_a_case(arriving):
    """The queue changed under the open case, sometimes to as many rows as
    before, so that the list's height says nothing about its layout."""
    old = [_summary(f"c{i:03}") for i in range(62)]
    new = [_summary(f"b{i:03}") for i in range(arriving)] + old[: 62 - min(arriving, 30)]
    app = BenchApp()
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[_view(*old), _view(*new)]),
    ), patch.object(ConnectionStatus, "_check_health", AsyncMock()), patch.object(
        BenchApp, "_poll_escalations", AsyncMock()
    ):
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            queue = app.screen
            panel = queue.query_one(CaseBenchPanel)
            list_view = panel.query_one("#case-list", ListView)
            list_view.index = _rows(panel).index("c002")
            await app.push_screen(Screen())
            await panel._refresh()
            await pilot.pause()
            await app.pop_screen()
            await _settle(pilot)
            assert app.screen is queue
            assert _highlighted(panel) == "c002"
            assert list_view.region.contains_region(list_view.highlighted_child.region)
            # Nothing is left to move the view later.
            assert panel._scroll_owed is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("cursor", "scroll"),
    [("c001", 34), ("c059", 5), (None, 34)],
    ids=["down", "up", "no-cursor"],
)
async def test_a_list_scrolled_away_from_the_cursor_stays_where_it_is(cursor, scroll):
    """The operator scrolls to read, which leaves the cursor behind."""
    cases = [_summary(f"c{i:03}") for i in range(80)]
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[_view(*cases), _view(*cases, _summary("new"))]),
    ):
        async with app.run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            if cursor is not None:
                list_view.index = _rows(panel).index(cursor)
            await pilot.pause()
            list_view.scroll_to(y=scroll, animate=False, immediate=True)
            await pilot.pause()
            assert list_view.scroll_offset.y == scroll
            await panel._refresh()
            await _settle(pilot)
            assert _highlighted(panel) == cursor
            assert list_view.scroll_offset.y == scroll


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("result", "answers"),
    [
        (CaseBenchView(), True),
        (CaseBenchError("core answered 500"), True),  # an error is an answer too
        (CoreUnreachableError({}), False),
    ],
)
async def test_the_panel_says_when_core_answered(result, answers):
    """The app uses it to notice at once that core is back."""
    answered = []

    class App_(_Harness):
        def on_case_bench_panel_core_answered(self, message) -> None:
            answered.append(message)

    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[result]),
    ):
        async with App_(panel).run_test() as pilot:
            await pilot.pause()
            assert bool(answered) is answers


@pytest.mark.asyncio
async def test_a_selection_opens_the_case_the_operator_saw():
    """Enter is pressed, then a refresh replaces the rows before the message is
    handled: the case that was under the cursor is the one that opens."""
    panel = CaseBenchPanel(AsyncMock(), refresh_seconds=3600)
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(side_effect=[
            _view(_summary("a"), _summary("b")), _view(_summary("b"), _summary("c")),
        ]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            list_view = panel.query_one("#case-list", ListView)
            index = _rows(panel).index("a")
            selected = ListView.Selected(list_view, list_view.children[index], index)
            await panel._refresh()
            panel.on_list_view_selected(selected)
            await pilot.pause()
            assert app.last_selection is not None
            assert app.last_selection.case_id == "a"
