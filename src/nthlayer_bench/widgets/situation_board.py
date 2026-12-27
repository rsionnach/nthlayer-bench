"""Situation board panel — system-state-at-a-glance dashboard.

Composes three sections (portfolio counts, recent breach feed, active
queue summary) into one scrollable view. Renders the plain-text output
of :func:`render_situation_board`.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import VerticalScroll

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.situation_board import (
    CoreUnreachableError,
    SituationBoardError,
    SituationBoardView,
    fetch_situation_board,
    render_situation_board,
)
from nthlayer_bench.widgets.core_text import CoreText
from nthlayer_bench.widgets.polling import PollingPanel


class SituationBoardPanel(PollingPanel, VerticalScroll):
    """Dashboard panel mounted in :class:`SituationBoardScreen`."""

    DEFAULT_CSS = """
    SituationBoardPanel {
        padding: 1;
        width: 1fr;
        height: 1fr;
    }
    SituationBoardPanel #error { color: $error; text-style: bold; }
    """

    def __init__(self, client: CoreAPIClient) -> None:
        super().__init__()
        self._client = client

    def compose(self) -> ComposeResult:
        yield CoreText(id="body")
        yield CoreText(id="error")

    async def _do_refresh(self) -> None:
        try:
            view = await fetch_situation_board(self._client)
        except CoreUnreachableError:
            self._render_error("Core unreachable — retrying.")
            return
        except SituationBoardError as exc:
            self._render_error(f"Situation board unavailable: {exc}")
            return
        self._render_view(view)

    def _render_view(self, view: SituationBoardView) -> None:
        self.query_one("#error", CoreText).update("")
        self.query_one("#body", CoreText).update(render_situation_board(view))

    def _render_error(self, message: str) -> None:
        self.query_one("#body", CoreText).update("")
        self.query_one("#error", CoreText).update(message)
