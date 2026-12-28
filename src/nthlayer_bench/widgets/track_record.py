"""Track record panel — what became of respond's proposals.

Mounts in :class:`TrackRecordScreen`. The counts are the plain text of
:func:`render_track_record`; the proposals respond was sure of and an
operator rejected are a list, so that one can be opened.
"""
from __future__ import annotations

from dataclasses import dataclass

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Label, ListItem, ListView, Static

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.track_record import (
    CONFIDENT,
    CoreUnreachableError,
    ProposalRecord,
    Range,
    TrackRecord,
    TrackRecordError,
    confident_rejected,
    fetch_track_record,
    rejected_line,
    render_track_record,
)
from nthlayer_bench.widgets.core_text import CoreText
from nthlayer_bench.widgets.polling import PollingPanel

# Slower than the other panels: a refresh can read thousands of verdicts, and
# a track record changes by a handful in an hour.
TRACK_RECORD_REFRESH_SECONDS = 30.0
# Rebuilding a list of thousands of rows stalls the terminal for seconds.
MAX_ROWS = 200


class RejectedRow(ListItem):
    """One rejected proposal. Nothing about it changes once it is rejected."""

    def __init__(self, proposal: ProposalRecord) -> None:
        super().__init__(Label(rejected_line(proposal), markup=False))
        self.proposal = proposal


class TrackRecordPanel(PollingPanel, Vertical):
    """The track record over one range, which :meth:`next_range` changes."""

    DEFAULT_CSS = """
    TrackRecordPanel { padding: 1; width: 1fr; height: 1fr; }
    TrackRecordPanel #counts { height: auto; max-height: 60%; }
    TrackRecordPanel #rejected-title { padding-top: 1; }
    TrackRecordPanel #rejected { height: 1fr; }
    TrackRecordPanel #rejected Label { width: 1fr; }
    TrackRecordPanel #status { color: $text-muted; }
    TrackRecordPanel #error { color: $error; text-style: bold; }
    """

    @dataclass
    class ProposalSelected(Message):
        """Fired when the operator selects a rejected proposal."""

        proposal: ProposalRecord

    def __init__(
        self,
        client: CoreAPIClient,
        *,
        refresh_seconds: float = TRACK_RECORD_REFRESH_SECONDS,
    ) -> None:
        super().__init__(refresh_seconds=refresh_seconds)
        self._client = client
        self._range = Range.DAY

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="counts"):
            yield CoreText(id="body")
        yield Static(id="rejected-title", markup=False)
        yield ListView(id="rejected")
        yield CoreText(id="status")
        yield CoreText(id="error")

    def next_range(self) -> None:
        """Count over the next range: 24 h, 7 d, all, and round again."""
        self._range = self._range.next()
        self.show_status(f"Reading {self._range.label}…")
        self.refresh_soon()

    def show_status(self, text: str) -> None:
        self.query_one("#status", CoreText).update(text)

    async def _refresh(self) -> None:
        # A range picked during a read, even one that fails, is read next: its
        # own refresh was dropped, and the timer's is half a minute away.
        range_ = None
        while range_ is not self._range:
            range_ = self._range
            await super()._refresh()

    async def _do_refresh(self) -> None:
        range_ = self._range
        try:
            record = await fetch_track_record(self._client, range_)
        except CoreUnreachableError:
            self._render_error("Core unreachable — retrying.")
        except TrackRecordError as exc:
            self._render_error(f"Track record unavailable: {exc}")
        else:
            if range_ is self._range:
                await self._render_record(record)

    async def _render_record(self, record: TrackRecord) -> None:
        self.query_one("#error", CoreText).update("")
        self.show_status("")
        self.query_one("#body", CoreText).update(render_track_record(record))
        rejected = confident_rejected(record.proposals)
        shown = f"; the last {MAX_ROWS} are listed" if len(rejected) > MAX_ROWS else ""
        self.query_one("#rejected-title", Static).update(
            f"Confident and rejected ({len(rejected)}), at {CONFIDENT:.2f} or above{shown}. Enter opens the case."
        )
        await self._show_rejected(rejected[:MAX_ROWS])

    async def _show_rejected(self, rejected: list[ProposalRecord]) -> None:
        """Rebuild the list only when it changed, with the cursor kept on its
        proposal."""
        list_view = self.query_one("#rejected", ListView)
        if [row.proposal for row in list_view.query(RejectedRow)] == rejected:
            return
        current = list_view.highlighted_child
        kept = current.proposal.verdict_id if isinstance(current, RejectedRow) else None
        ids = [proposal.verdict_id for proposal in rejected]
        with self.app.batch_update():
            await list_view.clear()
            await list_view.extend(RejectedRow(proposal) for proposal in rejected)
            if ids:
                list_view.index = ids.index(kept) if kept in ids else 0

    def _render_error(self, message: str) -> None:
        # The last counts stay: they are still the newest there are.
        self.show_status("")
        self.query_one("#error", CoreText).update(message)

    def on_list_view_selected(self, event: ListView.Selected) -> None:
        if isinstance(event.item, RejectedRow):
            self.post_message(self.ProposalSelected(event.item.proposal))
