"""Track record screen — what became of respond's proposals.

Pushed from :class:`CaseBenchScreen` with ``t``, beside the situation board.
``r`` changes the range; Enter on a rejected proposal opens its case.
"""
from __future__ import annotations

import contextlib
import logging

from textual.app import ComposeResult
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.screen import Screen
from textual.widgets import Footer, Header

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.thresholds import describe_exception
from nthlayer_bench.sre.track_record import ProposalRecord, find_case_id
from nthlayer_bench.widgets.track_record import TrackRecordPanel

logger = logging.getLogger(__name__)


class TrackRecordScreen(Screen):
    """Proposals and decisions, over a day, a week or everything."""

    AUTO_FOCUS = "#rejected"

    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("q", "app.pop_screen", "Back", show=False),
        Binding("r", "next_range", "Range"),
    ]

    def __init__(self, client: CoreAPIClient) -> None:
        """``client`` is the app-shared :class:`CoreAPIClient`; screens
        must not construct their own clients (the app owns the
        connection-pool lifecycle)."""
        super().__init__()
        self._client = client
        # The proposal whose case is being looked up.
        self._opening: ProposalRecord | None = None

    def compose(self) -> ComposeResult:
        yield Header()
        yield TrackRecordPanel(self._client)
        yield Footer()

    def action_next_range(self) -> None:
        self.query_one(TrackRecordPanel).next_range()

    def on_track_record_panel_proposal_selected(
        self, event: TrackRecordPanel.ProposalSelected
    ) -> None:
        if self._opening == event.proposal:
            return
        self._opening = event.proposal
        self.query_one(TrackRecordPanel).show_status("Opening the case…")
        # Exclusive: Enter on another proposal replaces a lookup in flight.
        self.run_worker(self._open_case(event.proposal), exclusive=True)

    async def _open_case(self, proposal: ProposalRecord) -> None:
        from nthlayer_bench.screens.case_detail import CaseDetailScreen

        try:
            case_id = await find_case_id(self._client, proposal)
        except CoreUnreachableError:
            self.notify("Core unreachable: the case was not opened.", severity="error")
            return
        except Exception as exc:
            # An exception that leaves a worker ends the app.
            logger.exception("track_record_open_failed")
            self.notify(f"The case was not opened: {describe_exception(exc)}", severity="error")
            return
        finally:
            # Not when replaced: the lookup in flight is another proposal's.
            if self._opening == proposal:
                self._opening = None
                with contextlib.suppress(NoMatches):  # the screen was closing
                    self.query_one(TrackRecordPanel).show_status("")
        if case_id is None:
            self.notify("Core has no case for this proposal.", severity="warning")
        elif self.app.screen is self:  # the operator may have left meanwhile
            self.app.push_screen(CaseDetailScreen(self._client, case_id))
