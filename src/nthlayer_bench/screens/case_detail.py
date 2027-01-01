"""Case detail screen — operator's working view of a single case.

Two-pane layout:

- **Left context pane (36 cols)** — case ID and the live reasoning
  capture panel (operator notes feed + input).
- **Right pane (1fr)** — the paging brief (severity, summary, likely
  cause, blast radius, recommended action) with state-aware refresh, and
  the context the service's manifest gives.

Reachable directly via ``--case-id`` (BenchApp pushes this screen on
mount) or by selecting a case in the case bench. Press ``r`` for the
post-incident review, ``x`` to reject respond's pending remediation
proposal and close the case (opensrm-5rjv), ``a`` to approve it
(opensrm-bjay), each once core has said who the operator is
(opensrm-hz6y); ``escape`` returns to the previous screen.
"""
from __future__ import annotations

import logging
import weakref
from collections.abc import Awaitable, Callable
from datetime import datetime, timezone
from functools import partial

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import Screen
from textual.widgets import Footer, Header, Static

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.quitting import DECISION_WORK
from nthlayer_bench.screens.approve_proposal import ApproveProposalScreen
from nthlayer_bench.screens.reject_proposal import RejectProposalScreen
from nthlayer_bench.sre.brief import BriefError
from nthlayer_bench.sre.operator_check import (
    OperatorCheck,
    Refusal,
    check_operator,
    decision_refusal,
    refusal_message,
)
from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OperatorIdentity,
    operator_identity,
)
from nthlayer_bench.sre.remediation_approve import (
    INELIGIBLE_MESSAGES as APPROVE_INELIGIBLE_MESSAGES,
    RETRYABLE as APPROVE_RETRYABLE,
    ApproveOutcome,
    ApproveResult,
    ApproveTarget,
    approve_once,
    build_approval_verdict,
    load_approve_target,
    outcome_message as approve_outcome_message,
)
from nthlayer_bench.sre.remediation_reject import (
    INELIGIBLE_MESSAGES,
    RETRYABLE,
    Ineligible,
    RejectOutcome,
    RejectResult,
    RejectTarget,
    build_reject_override,
    load_reject_target,
    outcome_message,
    reject_once,
)
from nthlayer_bench.sre.thresholds import describe_exception
from nthlayer_bench.widgets.case_brief import CaseBriefPanel
from nthlayer_bench.widgets.core_text import CoreText
from nthlayer_bench.widgets.reasoning_capture import ReasoningCapturePanel

logger = logging.getLogger(__name__)


# Cases with a decision (reject or approve) in flight, per app. App-level
# because the writes outlive the screen: a reopened case is a new
# CaseDetailScreen, and a guard held on the screen would let it start a
# second decision while the first is still writing. One claim covers both
# kinds, so a reject and an approve of one case never write at once. Between
# Benches core's lease does the same (sre/decision_lease.py).
# Single-threaded event loop, so check-and-add cannot interleave (the
# skip-if-busy rule, CLAUDE.md rule 4).
_DECISIONS_IN_FLIGHT: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()


def _decisions_in_flight(app: object) -> set[str]:
    return _DECISIONS_IN_FLIGHT.setdefault(app, set())


class CaseDetailScreen(Screen):
    """Full-viewport view of a single case for the operator on bench."""

    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("q", "app.pop_screen", "Back", show=False),
        Binding("r", "open_review", "Review"),
        Binding("x", "reject_proposal", "Reject proposal"),
        Binding("a", "approve_proposal", "Approve proposal"),
    ]

    def action_open_review(self) -> None:
        """Push the post-incident review screen for this case."""
        # Deferred import: same rationale as BenchApp.on_mount — keeps
        # the screens/ subpackage out of the import path for headless
        # test construction and avoids future detail↔review cycles.
        from nthlayer_bench.screens.case_review import CaseReviewScreen
        self.app.push_screen(CaseReviewScreen(self._client, self._case_id))

    # 36 cols on the context pane fits the case ID and the notes at the
    # standard 80-col terminal layout, leaving 44 cols for the brief on the
    # right. Adjust together if either pane grows new fields.
    DEFAULT_CSS = """
    CaseDetailScreen {
        layout: vertical;
    }
    CaseDetailScreen #body {
        height: 1fr;
    }
    CaseDetailScreen #context-pane {
        width: 36;
        border-right: solid $primary;
        padding: 1;
    }
    CaseDetailScreen #context-title {
        text-style: bold;
    }
    """

    def __init__(self, client: CoreAPIClient, case_id: str) -> None:
        """``client`` is the app-shared :class:`CoreAPIClient` (from
        ``BenchApp.client``); screens must not construct their own clients
        — the app owns the connection-pool lifecycle. ``case_id`` is the
        case to display."""
        super().__init__()
        self._client = client
        self._case_id = case_id
        # A reject core did not finish or was not sent (RETRYABLE): the next ``x`` replays
        # this exact body, which core accepts as an identical override.
        self._pending_reject: tuple[RejectTarget, dict | None] | None = None
        self.last_reject_outcome: RejectOutcome | None = None
        # An approval not confirmed or not sent (remediation_approve.RETRYABLE):
        # the next ``a`` replays this exact verdict, fixed id and all.
        self._pending_approval: tuple[ApproveTarget, dict] | None = None
        self.last_approve_outcome: ApproveOutcome | None = None
        # Why the last x or a was not offered, None if it was [opensrm-hz6y].
        self.last_refusal: Refusal | None = None
        # True from x or a until the read on this screen ends or hands off to the writes.
        self._reading = False

    @property
    def has_pending_reject(self) -> bool:
        """True while a reject not finished, or not sent, waits for a retry."""
        return self._pending_reject is not None

    @property
    def has_pending_approval(self) -> bool:
        """True while an approval not confirmed, or not sent, waits for a retry."""
        return self._pending_approval is not None

    @property
    def case_id(self) -> str:
        """Public accessor — used by the case bench's double-push guard
        to compare the topmost screen's case against an incoming
        selection without reaching into private attrs."""
        return self._case_id

    def _app_identity(self, attribute: str) -> OperatorIdentity:
        """An identity the app holds, or the role label on an app that has
        none (tests mount screens on bare apps)."""
        identity = getattr(self.app, attribute, None)
        if isinstance(identity, OperatorIdentity):
            return identity
        return operator_identity(DEFAULT_OPERATOR)

    async def _identify(self, *, approving: bool) -> OperatorIdentity | None:
        """Who decides, asked of core now: a restarted core may have other
        tokens. None, having said why, when they may not."""
        check = await check_operator(self._client, self._app_identity("named_operator"))
        self._tell_app(check)
        self.last_refusal = decision_refusal(check, approving=approving)
        if self.last_refusal is None:
            return check.identity
        self._say(refusal_message(self.last_refusal, check, approving=approving), "warning")
        return None

    def _tell_app(self, check: OperatorCheck) -> None:
        """Have the app's identity, and so its header and the author of new
        notes, follow what core just said."""
        operator_checked = getattr(self.app, "operator_checked", None)
        if callable(operator_checked):
            operator_checked(check)

    def action_reject_proposal(self) -> None:
        """Offer to reject respond's pending remediation proposal.

        The work runs in workers, never in the key handler: Textual awaits
        an async action in the message loop, so a slow core (each call may
        retry for minutes) would otherwise hold every key, escape included.
        The read before a dialog runs on this screen and dies with it; a retry
        and the writes run on the app, so leaving the screen cannot cut a
        reject off.
        """
        if not self._claim_decision():
            self.app.notify("A reject or approval of this case is still in flight.",
                            severity="warning", markup=False)
            return
        self._start_flow(self._reject_flow, "reject-proposal", retry=self.has_pending_reject)

    def _start_flow(
        self, flow: Callable[[bool], Awaitable[None]], group: str, *, retry: bool
    ) -> None:
        """Read the case, then ask or send. A retry is decided already: no
        dialog asks again. So it is the app's work, as the writes are: leaving
        the case does not stop it, a quit waits for it, and the Bench stays open
        if it is not sent."""
        if retry:
            self.app.run_worker(flow(retry), group=DECISION_WORK)
        else:
            self._reading = True
            self.run_worker(flow(retry), group=group)

    def on_unmount(self) -> None:
        # Textual cancels this screen's workers on unmount; a read worker
        # cancelled before it started never reaches its finally, and the
        # app-level claim would block this case for the rest of the session.
        if self._reading:
            self._reading = False
            self._release_decision(self.app)

    def _nowhere_to_ask(self, retry: bool) -> bool:
        """True when the operator has left the case. A retry gets here when
        respond has made another proposal, and then they are told."""
        if self in self.app.screen_stack:
            return False
        if retry:
            self._say(f"{INELIGIBLE_MESSAGES[Ineligible.NEW_PROPOSAL]} Your decision on the"
                      " earlier one was not sent.", "warning")
        return True

    def _say(self, message: str, severity: str) -> None:
        """A toast about this case, which it names once the operator has left:
        what is on the screen then is something else."""
        if self not in self.app.screen_stack:
            message = f"Case {self._case_id}: {message}"
        self.app.notify(message, severity=severity, markup=False)

    @staticmethod
    def _tell_not_taken(app: object) -> None:
        """Core does not have a decision as the operator meant it: a Bench that
        is quitting stays open."""
        decision_not_taken = getattr(app, "decision_not_taken", None)
        if callable(decision_not_taken):
            decision_not_taken()

    def _report_outcome(self, app: App, severity: str, message: str) -> None:
        """Show how a decision ended. The message tables give "information" to
        the outcomes in which core has it as the operator meant it, and to no
        other."""
        self._say(message, severity)
        if severity != "information":
            self._tell_not_taken(app)

    def _claim_decision(self) -> bool:
        """Mark this case's decision in flight; False if one already is."""
        in_flight = _decisions_in_flight(self.app)
        if self._case_id in in_flight:
            return False
        in_flight.add(self._case_id)
        return True

    def _release_decision(self, app: object) -> None:
        _decisions_in_flight(app).discard(self._case_id)

    async def _reject_flow(self, retry: bool) -> None:
        app = self.app
        handed_off = False
        try:
            operator = await self._identify(approving=False)
            if operator is None:
                return
            try:
                target = await load_reject_target(self._client, self._case_id)
            except Exception as exc:
                self._report_unread(exc)
                return
            if isinstance(target, Ineligible):
                # Closed or overridden elsewhere since: a stored retry is stale.
                self._pending_reject = None
                self._say(INELIGIBLE_MESSAGES[target], "warning")
                return
            if target.override_recorded:
                # The reject was confirmed before and its override landed;
                # only the resolve is left, so no second dialog.
                self._pending_reject = None
                self._start_write(target, None)
                handed_off = True
                return
            pending = self._pending_reject
            if pending is not None and pending[0].remediation_id == target.remediation_id:
                # Not confirmed, or not sent: replay the same body,
                # which core accepts as an identical override.
                self._start_write(*pending)
                handed_off = True
                return
            self._pending_reject = None
            if self._nowhere_to_ask(retry):
                return
            self.app.push_screen(
                RejectProposalScreen(target),
                callback=partial(self._on_reject_confirmed, target, operator),
            )
        finally:
            # Also on cancellation (the screen popped mid-read).
            self._reading = False
            if not handed_off:
                self._release_decision(app)
                if retry:
                    self._tell_not_taken(app)

    def _on_reject_confirmed(
        self, target: RejectTarget, operator: OperatorIdentity, reason: str | None,
    ) -> None:
        if reason is None:
            return
        if not self._claim_decision():
            self.app.notify("Another reject or approval of this case is in flight; nothing was sent.",
                            severity="warning", markup=False)
            self._tell_not_taken(self.app)
            return
        # Built once: a retry must replay this body exactly.
        body = build_reject_override(target, reason, now=datetime.now(timezone.utc),
                                     reviewer=operator.recorded)
        self._start_write(target, body)

    def _report_unread(self, exc: Exception) -> None:
        """Say why the case could not be read; nothing was sent to core."""
        if isinstance(exc, BriefError):
            reason = str(exc)
        else:
            logger.error("decision_read_failed", exc_info=exc)
            reason = describe_exception(exc)
        self._say(f"Could not read the case: {reason}", "error")

    def _start_write(self, target: RejectTarget, body: dict | None) -> None:
        """Hand the writes to an app worker; it releases the case's claim."""
        self.app.run_worker(self._write(target, body), group=DECISION_WORK)

    async def _write(self, target: RejectTarget, body: dict | None) -> None:
        app = self.app
        try:
            try:
                result = await reject_once(self._client, target, body)
            except Exception:
                # Core may have recorded the override; the retry reads the
                # case again to find out [opensrm-6ec6].
                logger.exception("reject_failed")
                result = RejectResult(RejectOutcome.UNREACHABLE)
            self.last_reject_outcome = result.outcome
            self._pending_reject = (target, body) if result.outcome in RETRYABLE else None
            severity, message = outcome_message(result)
            self._report_outcome(app, severity, message)
        finally:
            self._release_decision(app)

    def action_approve_proposal(self) -> None:
        """Offer to approve respond's pending remediation proposal.

        Runs as the reject does (see :meth:`action_reject_proposal`): the
        read on this screen, the write on the app, under the same per-case
        claim.
        """
        if not self._claim_decision():
            self.app.notify("A reject or approval of this case is still in flight.",
                            severity="warning", markup=False)
            return
        self._start_flow(self._approve_flow, "approve-proposal", retry=self.has_pending_approval)

    async def _approve_flow(self, retry: bool) -> None:
        app = self.app
        handed_off = False
        try:
            operator = await self._identify(approving=True)
            if operator is None:
                return
            try:
                target = await load_approve_target(self._client, self._case_id)
            except Exception as exc:
                self._report_unread(exc)
                return
            if isinstance(target, Ineligible):
                # Approved, rejected or closed since: a stored retry is stale.
                self._pending_approval = None
                self._say(APPROVE_INELIGIBLE_MESSAGES[target], "warning")
                if target is Ineligible.ALREADY_APPROVED:
                    # What a retry was for: core took the first one, and its
                    # answer was lost, or someone else approved.
                    retry = False
                return
            pending = self._pending_approval
            if pending is not None and pending[0].remediation_id == target.remediation_id:
                # Not confirmed, or not sent: replay the same verdict.
                self._start_approve_write(*pending)
                handed_off = True
                return
            self._pending_approval = None
            if self._nowhere_to_ask(retry):
                return
            self.app.push_screen(
                ApproveProposalScreen(target),
                callback=partial(self._on_approve_confirmed, target, operator),
            )
        finally:
            self._reading = False
            if not handed_off:
                self._release_decision(app)
                if retry:
                    self._tell_not_taken(app)

    def _on_approve_confirmed(
        self, target: ApproveTarget, operator: OperatorIdentity, reason: str | None,
    ) -> None:
        if reason is None:
            return
        if not self._claim_decision():
            self.app.notify("Another reject or approval of this case is in flight; nothing was sent.",
                            severity="warning", markup=False)
            self._tell_not_taken(self.app)
            return
        # Built once: a retry must replay this verdict exactly.
        verdict = build_approval_verdict(target, reason, now=datetime.now(timezone.utc),
                                         reviewer=operator.recorded)
        self._start_approve_write(target, verdict)

    def _start_approve_write(self, target: ApproveTarget, verdict: dict) -> None:
        """Hand the write to an app worker; it releases the case's claim."""
        self.app.run_worker(self._approve_write(target, verdict), group=DECISION_WORK)

    async def _approve_write(self, target: ApproveTarget, verdict: dict) -> None:
        app = self.app
        try:
            try:
                result = await approve_once(self._client, target, verdict)
            except Exception:
                # Core may have stored it: the retry sends the same verdict,
                # which core keeps once [opensrm-6ec6].
                logger.exception("approve_failed")
                result = ApproveResult(ApproveOutcome.UNREACHABLE)
            self.last_approve_outcome = result.outcome
            self._pending_approval = (
                (target, verdict) if result.outcome in APPROVE_RETRYABLE else None)
            severity, message = approve_outcome_message(result)
            self._report_outcome(app, severity, message)
        finally:
            self._release_decision(app)

    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="body"):
            with Vertical(id="context-pane"):
                yield Static("Case Context", id="context-title", markup=False)
                yield CoreText(f"ID: {self._case_id}", id="context-id")
                # Pass the app-shared write queue so the panel can
                # enqueue offline-typed notes (Bead 9b). Falls back to
                # legacy "keep input on error" behaviour if the app
                # doesn't expose one.
                write_queue = getattr(self.app, "write_queue", None)
                yield ReasoningCapturePanel(
                    self._client, self._case_id,
                    operator=partial(self._app_identity, "identity"),
                    named_operator=partial(self._app_identity, "named_operator"),
                    write_queue=write_queue,
                    drafts=getattr(self.app, "drafts", None),
                )
            yield CaseBriefPanel(self._client, self._case_id)
        yield Footer()
