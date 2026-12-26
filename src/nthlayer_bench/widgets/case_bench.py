"""Case bench panel — operator's queue, priority-grouped, selectable.

Mounts in :class:`CaseBenchScreen` (the bench's default view). Polls
``fetch_case_bench`` every 5s; renders a :class:`ListView` of selectable
case rows interleaved with priority section headers. Selecting a case
posts a :class:`CaseSelected` message that the screen catches to push
:class:`CaseDetailScreen` for that case_id.

Same patterns as :class:`CaseBriefPanel` and :class:`CaseReviewPanel`:
asyncio.Lock skip-if-locked refresh, on_unmount timer cleanup, and
``markup=False`` on data-bearing widgets so LLM-produced briefing text
can't reformat the panel.

Each row carries its own case, and no widget id is made from a case id:
core accepts any non-blank string as one, Textual does not [opensrm-9t7p].
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
from dataclasses import dataclass

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.css.query import NoMatches
from textual.message import Message
from textual.timer import Timer
from textual.widgets import Label, ListItem, ListView, Static

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.case_bench import (
    CaseBenchError,
    CaseBenchView,
    CaseSummary,
    CoreUnreachableError,
    fetch_case_bench,
)

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 5.0


class PriorityHeader(ListItem):
    """Section header row. The cursor can rest on it; it opens nothing."""

    def __init__(self, priority: str) -> None:
        super().__init__(Label(priority, markup=False), classes="priority-header")
        self.priority = priority

    @property
    def row_key(self) -> tuple[str, str]:
        return ("header", self.priority)


class CaseRow(ListItem):
    """One case. ``summary`` is the case as last shown on this row."""

    def __init__(self, summary: CaseSummary) -> None:
        self._label = Label(_format_row(summary), markup=False)
        super().__init__(self._label)
        self.summary = summary

    @property
    def row_key(self) -> tuple[str, str]:
        return ("case", self.summary.case_id)

    def show(self, summary: CaseSummary) -> None:
        """Show newer details of the same case."""
        self.summary = summary
        self._label.update(_format_row(summary))


class CaseBenchPanel(Vertical):
    """Right-pane widget showing the live operator queue."""

    DEFAULT_CSS = """
    CaseBenchPanel {
        padding: 1;
        width: 1fr;
        height: 1fr;
    }
    CaseBenchPanel #title { text-style: bold; padding-bottom: 1; }
    CaseBenchPanel #status { color: $text-muted; padding-bottom: 1; }
    CaseBenchPanel #error  { color: $error; text-style: bold; }
    CaseBenchPanel ListView {
        height: 1fr;
    }
    CaseBenchPanel ListView > ListItem.priority-header {
        text-style: bold;
        background: $surface;
        padding: 0 1;
    }
    """

    @dataclass
    class CaseSelected(Message):
        """Fired when the operator selects a case row.

        The host screen catches this and pushes the case-detail screen
        for the selected case_id. Carrying the full ``CaseSummary`` lets
        the host pre-populate header text without an extra fetch.
        """

        summary: CaseSummary

    def __init__(self, client: CoreAPIClient, *, refresh_seconds: float = REFRESH_SECONDS) -> None:
        super().__init__()
        self._client = client
        self._refresh_seconds = refresh_seconds
        self._timer: Timer | None = None
        # Skip-if-locked guard against reentrant refresh — same rationale
        # as the brief and review panels.
        self._refresh_lock = asyncio.Lock()

    def compose(self) -> ComposeResult:
        yield Static("Active cases", id="title", markup=False)
        yield Static("", id="status", markup=False)
        yield Static("", id="error", markup=False)
        yield ListView(id="case-list")

    def on_mount(self) -> None:
        self._timer = self.set_interval(self._refresh_seconds, self._refresh)
        # Immediate first refresh; don't make the operator wait 5s to see
        # the queue. set_interval fires on the *next* tick.
        self.call_later(self._refresh)

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    async def _refresh(self) -> None:
        if self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            try:
                await self._do_refresh()
            except Exception as exc:
                # An exception leaving a timer callback ends the app, and the
                # same data would end it again on every relaunch. Say so here
                # and let the next tick try again [opensrm-9t7p].
                logger.exception("case_queue_refresh_failed")
                # The panel's own widgets are gone if it was closing.
                with contextlib.suppress(NoMatches):
                    self._render_error(f"Refresh failed ({type(exc).__name__}) — retrying.")

    async def _do_refresh(self) -> None:
        try:
            view = await fetch_case_bench(self._client)
        except CoreUnreachableError:
            self._render_error("Core unreachable — retrying.")
            return
        except CaseBenchError as exc:
            self._render_error(f"Bench unavailable: {exc}")
            return
        await self._render_view(view)

    async def _render_view(self, view: CaseBenchView) -> None:
        self.query_one("#error", Static).update("")
        if not view.flat:
            self.query_one("#status", Static).update("No active cases.")
        else:
            counts = ", ".join(
                f"{p}: {len(view.cases_by_priority[p])}" for p in view.ordered_priorities
            )
            self.query_one("#status", Static).update(counts)

        await self._show_rows(view)

    async def _show_rows(self, view: CaseBenchView) -> None:
        """Bring the list up to date without moving the operator's cursor.

        The same cases in the same order are updated in place. Any other
        change rebuilds the list and puts the cursor back on its row
        [opensrm-8545].
        """
        list_view = self.query_one("#case-list", ListView)
        rows: list[PriorityHeader | CaseRow] = []
        for priority in view.ordered_priorities:
            rows.append(PriorityHeader(priority))
            rows.extend(CaseRow(case) for case in view.cases_by_priority[priority])
        new_keys = [row.row_key for row in rows]
        old_keys = [child.row_key for child in list_view.children]

        if new_keys == old_keys:
            for shown, row in zip(list_view.children, rows):
                if isinstance(row, CaseRow):
                    shown.show(row.summary)
            return

        cursor = list_view.index
        with self.app.batch_update():
            await list_view.clear()
            await list_view.extend(rows)
            if cursor is not None and rows:
                list_view.index = _restored_cursor(old_keys[cursor], cursor, new_keys)
        # ListView scrolls to the new index before the new rows are laid out,
        # so on a list that grew it stops at the old list's end.
        self.call_after_refresh(_scroll_to_cursor, list_view)

    def _render_error(self, message: str) -> None:
        self.query_one("#status", Static).update("")
        self.query_one("#error", Static).update(message)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        """Translate the ListView selection into a CaseSelected message.

        Priority-header rows are not selectable cases — guard against the
        operator landing on one (the ListView still moves the cursor to
        them). Skip silently rather than posting a header as a case.

        The case comes from the selected row itself, so a refresh between
        the key press and this message cannot swap in another case.
        """
        if isinstance(event.item, CaseRow):
            self.post_message(self.CaseSelected(summary=event.item.summary))


def _scroll_to_cursor(list_view: ListView) -> None:
    row = list_view.highlighted_child
    if row is not None:
        list_view.scroll_to_widget(row, animate=False, immediate=True)


def _restored_cursor(
    key: tuple[str, str], old_index: int, new_keys: list[tuple[str, str]]
) -> int:
    """Where the cursor belongs after a rebuild (``new_keys`` is not empty).

    On the row it was on, wherever that row now is. If the row is gone, on
    the case now nearest that place in the list, never on a header: every
    header is followed by at least one case.
    """
    if key in new_keys:
        return new_keys.index(key)
    index = min(old_index, len(new_keys) - 1)
    return index + 1 if new_keys[index][0] == "header" else index


def _format_row(case: CaseSummary) -> str:
    age = f"{case.age_minutes}m" if case.age_minutes is not None else "—"
    briefing = f" — {case.briefing}" if case.briefing else ""
    return f"  {case.case_id}  {case.service}  [{case.state}]  age={age}{briefing}"
