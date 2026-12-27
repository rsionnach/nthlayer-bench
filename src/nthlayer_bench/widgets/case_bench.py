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
from nthlayer_bench.sre.thresholds import one_line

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


@dataclass(frozen=True)
class _Place:
    """Where the operator was in the list before a rebuild."""

    index: int | None
    """The cursor's position; None when nothing was highlighted."""
    key: tuple[str, str] | None
    """The ``row_key`` of the cursor's row."""
    cursor_in_view: bool
    scroll_y: float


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

    class CoreAnswered(Message):
        """Fired when core answered a fetch, if only with an error, so the
        app need not wait for its next health check to see core is back."""

    def __init__(self, client: CoreAPIClient, *, refresh_seconds: float = REFRESH_SECONDS) -> None:
        super().__init__()
        self._client = client
        self._refresh_seconds = refresh_seconds
        self._timer: Timer | None = None
        # Skip-if-locked guard against reentrant refresh — same rationale
        # as the brief and review panels.
        self._refresh_lock = asyncio.Lock()
        # Set while the list is being rebuilt. A rebuild that fails leaves it
        # for the next one, which finds no cursor in the emptied list.
        self._place: _Place | None = None
        # Set after a rebuild until the new rows are laid out.
        self._scroll_owed: _Place | None = None

    def compose(self) -> ComposeResult:
        yield Static("Active cases", id="title", markup=False)
        yield Static("", id="status", markup=False)
        yield Static("", id="error", markup=False)
        yield ListView(id="case-list")

    def on_mount(self) -> None:
        list_view = self.query_one("#case-list", ListView)
        # Immediate: a deferred call from an earlier layout could run after a
        # rebuild and take rows not laid out yet for laid out.
        self.screen.screen_layout_refresh_signal.subscribe(
            self, lambda _screen: self._on_layout(list_view), immediate=True
        )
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
                    # The log goes nowhere in a default run: say what it was.
                    detail = f"{type(exc).__name__}: {exc}"[:200]
                    self._render_error(f"Refresh failed ({detail}) — retrying.")

    async def _do_refresh(self) -> None:
        try:
            view = await fetch_case_bench(self._client)
        except CoreUnreachableError:
            self._render_error("Core unreachable — retrying.")
            return
        except CaseBenchError as exc:
            # Raised only for a status core sent, so core did answer.
            self.post_message(self.CoreAnswered())
            self._render_error(f"Bench unavailable: {exc}")
            return
        self.post_message(self.CoreAnswered())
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
        change rebuilds the list and puts the cursor back on its row, and
        the view back where it was if the operator had scrolled away from
        the cursor [opensrm-8545].
        """
        list_view = self.query_one("#case-list", ListView)
        rows: list[PriorityHeader | CaseRow] = []
        for priority in view.ordered_priorities:
            rows.append(PriorityHeader(priority))
            rows.extend(CaseRow(case) for case in view.cases_by_priority[priority])
        # If the keys match, these rows are never mounted: they only carry the
        # new details to the rows already shown.
        new_keys = [row.row_key for row in rows]
        old_keys = [child.row_key for child in list_view.children]

        if new_keys == old_keys:
            for shown, row in zip(list_view.children, rows):
                if isinstance(row, CaseRow):
                    shown.show(row.summary)
            return

        if self._place is None:
            self._place = _current_place(list_view)
        place = self._place
        # One update, so that the emptied list is never painted.
        with self.app.batch_update():
            await list_view.clear()
            await list_view.extend(rows)
            if place.index is not None and rows:
                list_view.index = _restored_cursor(place.key, place.index, new_keys)
        self._place = None
        # With no cursor ListView does not scroll, so there is nothing to undo.
        self._scroll_owed = place if place.index is not None else None

    def _on_layout(self, list_view: ListView) -> None:
        """Put the view back after a rebuild, once the new rows are laid out.

        A list that grew cannot scroll past its old end before that. The
        order is: ``_show_rows`` rebuilds and notes the scroll it owes; the
        screen lays the rows out and signals; this queues the scroll on the
        list, behind ListView's own two-step scroll to the new index. Ours
        takes two steps as well (no ``immediate``), so it comes last.
        """
        place, self._scroll_owed = self._scroll_owed, None
        if place is not None:
            list_view.call_after_refresh(_restore_scroll, list_view, place)

    def _render_error(self, message: str) -> None:
        self.query_one("#status", Static).update("")
        self.query_one("#error", Static).update(one_line(message))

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


def _current_place(list_view: ListView) -> _Place:
    row = list_view.highlighted_child
    top = list_view.scroll_y
    if row is None:
        return _Place(index=None, key=None, cursor_in_view=False, scroll_y=top)
    region = row.virtual_region
    return _Place(
        index=list_view.index,
        key=row.row_key,
        cursor_in_view=region.bottom > top and region.y < top + list_view.size.height,
        scroll_y=top,
    )


def _restore_scroll(list_view: ListView, place: _Place) -> None:
    cursor = list_view.highlighted_child
    if place.cursor_in_view and cursor is not None:
        list_view.scroll_to_widget(cursor, animate=False)
    else:
        list_view.scroll_to(y=place.scroll_y, animate=False)


def _restored_cursor(
    key: tuple[str, str] | None, old_index: int, new_keys: list[tuple[str, str]]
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
    return one_line(f"  {case.case_id}  {case.service}  [{case.state}]  age={age}{briefing}")
