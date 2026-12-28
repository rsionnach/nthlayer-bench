"""Case-detail right pane: state-aware paging brief.

Mounts in the case-detail screen, polls every 5s, and renders the
current ``PagingBrief`` for the selected case using Textual primitives,
with the context its service's manifest gives (``sre/case_context.py``)
below it.
Errors (case missing, anchor missing, core unreachable) render inline
rather than crashing the bench app.
"""
from __future__ import annotations

import contextlib
import logging

from textual.app import ComposeResult
from textual.containers import VerticalScroll
from textual.css.query import NoMatches
from textual.worker import Worker

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.brief import (
    NO_CAUSE,
    TAKE_OVER,
    AnchorVerdictMissingError,
    BriefError,
    BriefState,
    CaseNotFoundError,
    CoreUnreachableError,
    PagingBrief,
    build_paging_brief,
)
from nthlayer_bench.sre.case_context import find_snapshot, render_context
from nthlayer_bench.sre.thresholds import describe_exception
from nthlayer_bench.widgets.core_text import CoreText
from nthlayer_bench.widgets.polling import PollingPanel

logger = logging.getLogger(__name__)

# Placeholder strings for the "cause" line, keyed by lifecycle state.
# Other lines (status, recommended) inline their state-specific strings
# directly in _render_brief — they don't share a uniform shape with cause.
_CAUSE_PLACEHOLDER: dict[BriefState, str] = {
    "minimal": "Awaiting triage…",
    "triage_complete": "Investigation in progress",
    "investigation_complete": NO_CAUSE,
}


class CaseBriefPanel(PollingPanel, VerticalScroll):
    """Right-pane widget showing the live ``PagingBrief`` for a case.

    Refreshes every ``REFRESH_SECONDS`` (5s) regardless of case state.
    Terminal cases (resolved, escalated) don't generate new verdicts so
    polling is wasteful but harmless at v1.5 scale (see spec §Textual
    widget). v2 should consider backing off on terminal cases.

    The context comes from the snapshot that opened the incident, which never
    changes: it is read once, not at each refresh, and in a worker, so that a
    slow read does not hold up the brief. The panel scrolls, because a query
    can be longer than the screen.
    """

    DEFAULT_CSS = """
    CaseBriefPanel {
        padding: 1;
        width: 1fr;
        height: 1fr;
    }
    CaseBriefPanel #header { text-style: bold; }
    CaseBriefPanel #status { color: $text-muted; }
    CaseBriefPanel #context { margin-top: 1; }
    CaseBriefPanel #error  { color: $error; text-style: bold; }
    """

    def __init__(self, client: CoreAPIClient, case_id: str) -> None:
        super().__init__()
        self._client = client
        self._case_id = case_id
        # What the shown context was read for (PagingBrief.trigger_ids).
        self._context_of: frozenset[str] = frozenset()
        self._context_text = ""
        self._context_read: Worker[None] | None = None
        self._brief_shown = False

    def compose(self) -> ComposeResult:
        yield CoreText(id="header")
        yield CoreText(id="status")
        yield CoreText(id="summary")
        yield CoreText(id="cause")
        yield CoreText(id="blast")
        yield CoreText(id="recommended")
        yield CoreText(id="context")
        yield CoreText(id="error")

    async def _do_refresh(self) -> None:
        try:
            brief = await build_paging_brief(self._client, self._case_id)
        except CaseNotFoundError:
            self._render_error(f"Case {self._case_id!r} not found.")
            return
        except AnchorVerdictMissingError as exc:
            self._render_error(
                f"Data integrity issue: anchor verdict {exc} not found."
            )
            return
        except CoreUnreachableError:
            self._render_error("Core unreachable — retrying.")
            return
        except BriefError as exc:
            self._render_error(f"Brief unavailable: {exc}")
            return

        self._render_brief(brief)
        self._show_context()
        reading = self._context_read is not None and not self._context_read.is_finished
        if brief.trigger_ids != self._context_of and not reading:
            self._context_read = self.run_worker(self._read_context(brief), group="context")

    async def _read_context(self, brief: PagingBrief) -> None:
        """Read the snapshot the case names, and show its context. A read that
        fails says so in the block's place; the next refresh tries again."""
        try:
            snapshot = await find_snapshot(self._client, brief.service, brief.trigger_ids)
            self._context_text = render_context(snapshot, brief.service) if snapshot else ""
            self._context_of = brief.trigger_ids
        except Exception as exc:  # one leaving a worker ends the app
            text = f"Context  could not be read ({describe_exception(exc)}) — retrying."
            if text != self._context_text:  # logged once while it lasts
                logger.exception("case_context_failed case=%s", self._case_id)
            self._context_text = text
        # The panel's own widgets are gone if it was closing.
        with contextlib.suppress(NoMatches):
            self._show_context()

    def _show_context(self) -> None:
        # Not under an error: that stands in place of the whole brief.
        self._set("context", self._context_text if self._brief_shown else "")

    def _render_brief(self, brief: PagingBrief) -> None:
        self._brief_shown = True
        self._set("error", "")

        if brief.severity is None:
            self._set("header", f"Severity: unknown — {brief.service}")
        else:
            label = f"P{brief.severity}"
            self._set("header", f"{label}: {brief.service}")

        if brief.state == "remediation_proposed":
            self._set("status", "")
        elif brief.awaiting:
            self._set(
                "status",
                f"Status: {brief.state} (awaiting: {', '.join(brief.awaiting)})",
            )
        else:
            self._set("status", f"Status: {brief.state}")

        self._set("summary", f"What's happening: {brief.summary}")

        placeholder = _CAUSE_PLACEHOLDER.get(brief.state, "") if brief.awaiting else NO_CAUSE
        if brief.likely_cause:
            cause = brief.likely_cause
            if brief.cause_confidence is not None:
                cause += f" (confidence: {brief.cause_confidence:.2f})"
            self._set("cause", f"Likely cause: {cause}")
        elif placeholder:
            self._set("cause", f"Likely cause: {placeholder}")
        else:
            self._set("cause", "")

        if brief.blast_radius:
            self._set("blast", f"Blast radius: {', '.join(brief.blast_radius)}")
        else:
            self._set("blast", "")

        if brief.state == "remediation_proposed":
            if brief.approval_result:
                self._set("recommended", f"Approval result: {brief.approval_result}")
            elif brief.recommended_action:
                if brief.recommended_target:
                    self._set(
                        "recommended",
                        f"Recommended: {brief.recommended_action} on {brief.recommended_target}",
                    )
                else:
                    self._set("recommended", f"Recommended: {brief.recommended_action}")
            else:
                self._set("recommended", TAKE_OVER)
        elif "remediation" not in brief.awaiting:
            self._set("recommended", TAKE_OVER)
        elif brief.state == "investigation_complete":
            self._set("recommended", "Recommended: awaiting remediation proposal")
        else:
            self._set("recommended", "")

    def _render_error(self, message: str) -> None:
        # Inline error state — clears all positive-state fields so stale data
        # from a prior successful refresh doesn't mislead the operator.
        self._brief_shown = False
        for field_id in ("header", "status", "summary", "cause", "blast", "recommended", "context"):
            self._set(field_id, "")
        self._set("error", message)

    def _set(self, widget_id: str, text: str) -> None:
        widget = self.query_one(f"#{widget_id}", CoreText)
        widget.update(text)
