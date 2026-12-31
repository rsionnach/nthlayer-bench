"""NthLayer Bench Textual application.

Owns what every screen shares: the core client, the connection state and
operator shown in the header, the escalation toasts and the write queue.
"""

from __future__ import annotations

import asyncio
import logging
import math
import time
from collections.abc import Callable
from enum import Enum
from typing import TypeVar

import httpx
from textual.app import App, ComposeResult
from textual.containers import Container
from textual.content import Content
from textual.reactive import reactive
from textual.events import DeliveryComplete
from textual.notifications import SeverityLevel
from textual.timer import Timer
from textual.widgets import Footer, Header, Static

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench import __version__
from nthlayer_bench.quitting import decisions_sent, earlier_keys
from nthlayer_bench.sre.drafts import Drafts, DraftStore
from nthlayer_bench.sre.escalation import (
    EscalationEvent,
    EscalationMonitor,
    escalation_message,
)
from nthlayer_bench.sre.note_store import FileStore, LoadedNotes, NoteStore
from nthlayer_bench.sre.operator_check import OperatorCheck, check_operator
from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OperatorIdentity,
    operator_identity,
)
from nthlayer_bench.sre.reasoning_capture import summarise
from nthlayer_bench.sre.thresholds import describe_exception, one_line, plain_text
from nthlayer_bench.sre.write_queue import WriteQueue

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Notification poller cadence — the operator gets a toast within ~5s of
# a high/critical breach landing on core. Matches the brief/review/bench
# panel cadence so all bench polling is on a single tick budget.
ESCALATION_POLL_SECONDS = 5.0

# Write-queue drain cadence. Same 5s tick — operator gets queued notes
# replayed within one polling cycle of core recovering.
WRITE_QUEUE_DRAIN_SECONDS = 5.0

# How long a toast stays that shows what is shown nowhere else, such as the text
# of a note given up.
LAST_WORD_SECONDS = 60.0

# How often the Bench asks core who the operator is, besides on connecting and
# at each decision: a restarted core may have other tokens. It keeps the header
# and the author of new notes right; a decision asks core itself.
OPERATOR_CHECK_SECONDS = 30.0

# How long a quit waits for a decision before it says so. Until then more quits
# change nothing.
QUIT_NOTICE_SECONDS = 1.0

# A quit that comes sooner after the last one is the same key, held down: it must
# not cut off a decision the operator has only just been told about. Longer than
# keyboards wait before they repeat (0.66 s under X11, the longest default).
# Repeats further apart than this, from a keyboard set slower or a connection that
# stalls, still count as another quit.
QUIT_REPEAT_SECONDS = 0.7

# How long that toast stays, and so how often it is shown while the wait lasts.
QUIT_REMINDER_SECONDS = 10.0

# Map breach severity to Textual's toast severity (which controls
# colour/persistence). Hoisted to module scope so the mapping is
# greppable in one place — same idiom as the other module-level
# tables in the bench (PRIORITY_ORDER, _CAUSE_PLACEHOLDER, etc).
_SEVERITY_TO_TEXTUAL: dict[str, str] = {
    "critical": "error",     # red, persistent
    "high": "warning",       # orange
}


# Reconnect backoff schedule. On a clean health check we re-poll every
# BASE seconds. On consecutive failures the interval doubles until it
# caps at MAX — so a long core outage doesn't generate one health
# request per 5s for hours, but the operator still gets a status flip
# back to "Connected" within the cap once core returns.
RECONNECT_BASE_INTERVAL = 5.0
RECONNECT_MAX_INTERVAL = 60.0


def _compute_next_interval(consecutive_failures: int) -> float:
    """Pure helper for ``ConnectionStatus``: compute the next health-check
    delay given the current consecutive-failure count.

    failures=0 → BASE (clean state, normal cadence).
    failures≥1 → BASE * 2^failures, capped at MAX.
    Hoisted to module scope so unit tests can assert the full backoff
    schedule (5 → 10 → 20 → 40 → 60 → 60 …) without driving the
    Textual loop on real wall-clock waits.
    """
    if consecutive_failures <= 0:
        return RECONNECT_BASE_INTERVAL
    # 2 ** 1024, some 17 hours into an outage, does not fit in a float. The
    # interval is at its cap long before 2 ** 10.
    interval = RECONNECT_BASE_INTERVAL * 2 ** min(consecutive_failures, 10)
    return min(interval, RECONNECT_MAX_INTERVAL)


class ConnectionState(Enum):
    """What the last health check said. The value is the operator's text.

    The first four characters tell the states apart: a 40-column header
    shows no more.
    """

    CHECKING = "Checking core"
    CONNECTED = "Connected to core"
    DEGRADED = "Degraded core, data may be stale"
    DISCONNECTED = "No connection to core"


class ConnectionStatus(Static):
    """Polls nthlayer-core's /health and holds the resulting ``state``.

    It lives on the app's base screen, which the case queue always covers,
    so :class:`BenchApp` watches ``state`` and shows it in the header, on
    every screen [opensrm-8545].

    Reconnect attempts use exponential backoff: a single failure
    triggers a 10s retry, two failures 20s, then 40s, then capped at
    60s. On a successful check, the failure counter resets and the
    next poll fires at the BASE interval. Implemented via one-shot
    ``set_timer`` rescheduled by each ``_check_health`` invocation
    (Textual's ``set_interval`` is fixed-cadence; we need a dynamic
    interval driven by the result of the previous check).
    """

    state: reactive[ConnectionState] = reactive(ConnectionState.CHECKING, init=False)

    def __init__(self, core_url: str) -> None:
        super().__init__()
        self.core_url = core_url.rstrip("/")
        # Consecutive failure counter — drives the backoff schedule via
        # _compute_next_interval. Reset to 0 on every successful check
        # (whether 200 or non-200; only network-level failures count).
        self._consecutive_failures = 0
        # The unexpected failure last logged, so that one that lasts is
        # logged once.
        self._logged_failure = ""
        # The wait for the next check; None while a check is running.
        self._timer: Timer | None = None

    def on_mount(self) -> None:
        # Check immediately on mount; subsequent checks reschedule
        # themselves at the end of _check_health based on the result.
        self.call_later(self._check_health)

    def check_now(self) -> None:
        """Core answered another request: if the last check could not reach
        it, end the backoff wait. A check already running is left alone."""
        if self.state is ConnectionState.DISCONNECTED and self._timer is not None:
            self._timer.stop()
            self._timer = None
            self.call_later(self._check_health)

    async def _check_health(self) -> None:
        self._timer = None
        try:
            async with httpx.AsyncClient(timeout=5.0) as client:
                resp = await client.get(f"{self.core_url}/health")
                if resp.status_code == 200:
                    self.state = ConnectionState.CONNECTED
                    self._consecutive_failures = 0
                else:
                    self.state = ConnectionState.DEGRADED
                    # Non-200 still counts as a reachable core — degraded
                    # rather than disconnected. Keep poll cadence at BASE
                    # so operators see the recovery quickly.
                    self._consecutive_failures = 0
        except Exception as exc:
            # Whatever went wrong, core did not answer. An exception leaving
            # a timer callback ends the app [opensrm-6ec6].
            failure = describe_exception(exc)
            if not isinstance(exc, (httpx.RequestError, OSError)) and failure != self._logged_failure:
                logger.exception("health_check_failed")
            self._logged_failure = failure
            self.state = ConnectionState.DISCONNECTED
            self._consecutive_failures += 1
        else:
            self._logged_failure = ""

        next_seconds = _compute_next_interval(self._consecutive_failures)
        self._timer = self.set_timer(next_seconds, self._check_health)

    @property
    def is_connected(self) -> bool:
        return self.state is ConnectionState.CONNECTED


def _operator_label(identity: OperatorIdentity) -> str:
    """The operator in the header: the name, on this machine only, and
    whether core gets a hash of it instead (opensrm-mww9)."""
    return f"operator: {one_line(identity.name)}{' (hashed)' if identity.hashed else ''}"


class BenchApp(App):
    """NthLayer Bench — operator terminal UI."""

    TITLE = "NthLayer Bench"
    CSS = """
    BenchApp.-core-degraded HeaderTitle {
        color: $text-warning;
        text-style: bold;
    }
    BenchApp.-core-disconnected HeaderTitle {
        color: $text-error;
        text-style: bold;
    }
    #main {
        padding: 1;
    }
    """

    BINDINGS = [
        ("q", "quit", "Quit"),
    ]

    def __init__(
        self,
        core_url: str = "http://localhost:8000",
        *,
        initial_case_id: str | None = None,
        identity: OperatorIdentity | None = None,
        note_store: NoteStore | None = None,
        draft_store: DraftStore | None = None,
        no_store_reason: str = "",
    ) -> None:
        super().__init__()
        self.core_url = core_url
        self._initial_case_id = initial_case_id
        # Who is operating. ``named_operator`` is who they say they are
        # (opensrm-4ohq); ``identity`` is who core gets as the author of notes
        # and the reviewer of decisions: the same until core names the
        # token's principal (opensrm-hz6y).
        if identity is None:
            identity = operator_identity(DEFAULT_OPERATOR)
        self.named_operator = identity
        self.identity = identity
        self._operator_label = _operator_label(identity)
        self.sub_title = self._operator_label
        # Skip-if-locked guard, as for the escalation poll below.
        self._operator_lock = asyncio.Lock()
        # How many answers operator_checked has taken.
        self._operator_answers = 0
        # CoreAPIClient is async-managed; instantiated lazily so screens
        # share a single client instance per app run.
        self._client: CoreAPIClient | None = None
        # Escalation monitor is one-per-session. Owned by the app rather
        # than a screen so the toast surface is reachable from anywhere
        # the operator navigates.
        self._escalation_monitor = EscalationMonitor()
        # Skip-if-locked guard against reentrant polling — same idiom
        # as the panel widgets (CaseBenchPanel, SituationBoardPanel,
        # etc.). On a slow core, the 5s tick can fire while a previous
        # poll is still awaiting; without the lock both would observe
        # the same _seen_ids snapshot and dispatch the same toast twice.
        self._escalation_lock = asyncio.Lock()
        # True from a poll that failed unexpectedly until one core answers.
        self._escalations_failing = False
        # Write queue for operator notes that couldn't be submitted
        # because core was unreachable. The drain timer below replays
        # them; 409 conflict detection drops duplicates cleanly. Without a
        # note_store they do not outlive the app; no_store_reason is why there
        # is none, shown beside each queued note.
        self._note_store = note_store
        self._write_queue = WriteQueue(note_store, no_store_reason=no_store_reason)
        # Notes core did not take and the queue does not hold, for the operator
        # to send again or discard. The app's, not a case screen's: a draft must
        # still be here when its case is opened again.
        self._draft_store = draft_store
        self.drafts = Drafts(draft_store, no_store_reason=no_store_reason)
        # True while a quit waits (_quit), so that another starts no second wait.
        self._quitting = False
        # When the last quit came, held keys included.
        self._last_quit = -math.inf
        # True once the operator was told what it waits for: the next quit
        # leaves without it.
        self._may_leave = False
        # Shows that toast.
        self._quit_notice: Timer | None = None
        # How many decisions core did not confirm in this run. It only grows:
        # _quit compares it before and after its wait.
        self._not_taken = 0

    @property
    def write_queue(self) -> WriteQueue:
        """The app-shared queue of pending operator-note submissions.

        Reasoning-capture panels read this to count pending entries
        for their status line and to enqueue on
        :class:`CoreUnreachableError`. The app drains it on a 5s
        interval via :meth:`_drain_write_queue`.
        """
        return self._write_queue

    @property
    def client(self) -> CoreAPIClient:
        """Lazily-instantiated shared CoreAPIClient for child screens.

        Single instance per app run — screens that need core access pull
        from here rather than constructing their own clients, so the
        underlying httpx connection pool is shared and the lifecycle is
        the app's. Closed in :meth:`_on_exit_app`.
        """
        if self._client is None:
            self._client = CoreAPIClient(base_url=self.core_url)
        return self._client

    async def action_quit(self) -> None:
        """Quit, once core has what the operator decided [opensrm-5b6eg]."""
        now = time.monotonic()
        held_down = now - self._last_quit < QUIT_REPEAT_SECONDS
        self._last_quit = now
        if held_down:
            return
        if self._may_leave:
            logger.warning("quit_before_decision_confirmed")
            self.exit()
        elif not self._quitting:
            self._quitting = True
            # In a worker: the app has to go on handling keys and messages.
            self.run_worker(self._quit(), group="quit")

    async def _quit(self) -> None:
        not_taken = self._not_taken
        self._quit_notice = self.set_timer(QUIT_NOTICE_SECONDS, self._offer_to_leave)
        try:
            await earlier_keys(self)
            await decisions_sent(self)
            if self._not_taken == not_taken:
                self.exit()
            else:
                # A retry is only in memory, and why it is needed only on screen.
                self.notify("Core has not confirmed your decision, so the Bench is still open."
                            " Check the case and decide again if needed, or quit again to leave.",
                            title="Not quitting", severity="warning", timeout=LAST_WORD_SECONDS)
        finally:
            self._quit_notice.stop()
            self._quitting = self._may_leave = False

    def decision_not_taken(self) -> None:
        """A screen's word that core does not have a decision as it was meant."""
        self._not_taken += 1

    def _offer_to_leave(self) -> None:
        """Say what the quit waits for, again and again while it does. From now
        on the next quit leaves at once."""
        if not self._quitting:
            return  # the wait ended as the timer went off
        self._may_leave = True
        self.notify("Waiting for core to confirm your decision. Quit again to leave now:"
                    " the decision may then be lost.",
                    title="Quitting", severity="warning", timeout=QUIT_REMINDER_SECONDS)
        self._quit_notice = self.set_timer(QUIT_REMINDER_SECONDS, self._offer_to_leave)

    async def _on_exit_app(self) -> None:
        # Close the shared CoreAPIClient on app shutdown so the underlying
        # httpx connection pool isn't leaked. The client is lazy — only
        # close if it was actually instantiated. _on_exit_app is Textual's
        # cleanup hook fired during App.exit().
        #
        # try/finally chain: if close() raises (e.g. transport already
        # half-closed by a server hang-up), Textual's super()._on_exit_app
        # MUST still run so its message-loop teardown isn't stranded.
        try:
            if self._client is not None:
                await self._client.close()
        finally:
            self._client = None
            await super()._on_exit_app()

    def compose(self) -> ComposeResult:
        yield Header()
        yield ConnectionStatus(self.core_url)
        yield Container(
            Static(f"NthLayer Bench v{__version__}\n\nPhase 4 screens coming soon: Situation Board, Case Bench, Case Detail"),
            id="main",
        )
        yield Footer()

    def on_mount(self) -> None:
        # The poller keeps running under the screens pushed below.
        self._connection = self.query_one(ConnectionStatus)
        self.watch(self._connection, "state", self._show_connection)

        # CaseBenchScreen is always the home view — push it first so it
        # sits at the bottom of the screen stack. With --case-id, push
        # CaseDetailScreen on top; pressing escape from there pops back
        # to the bench (not the empty-app default Static), preserving
        # the operator's path back to their queue.
        #
        # Deferred imports: keep screens/ off the import path for headless
        # app construction (tests instantiate BenchApp without ever
        # pushing a screen) and avoid future app↔screens cycles if a
        # screen ever needs to import from app for navigation actions
        # or shared state.
        from nthlayer_bench.screens.case_bench import CaseBenchScreen
        self.push_screen(CaseBenchScreen(self.client))

        # Start the escalation poller. Toasts surface across any screen
        # the operator is on (bench, situation board, case detail,
        # review) — Textual's notify renders at app level, not per-screen.
        self.set_interval(ESCALATION_POLL_SECONDS, self._poll_escalations)
        # In a worker: awaited in the app's own message loop, a core that is down
        # would hold up its keys and toasts.
        self.run_worker(self._poll_escalations(), group="escalations")

        self.set_interval(OPERATOR_CHECK_SECONDS, self._check_operator)

        # Start the write-queue drainer. Operator notes that couldn't
        # be submitted live (core unreachable) replay automatically
        # within one tick of core recovering, those of an earlier run too.
        self._restore_notes()
        self.set_interval(WRITE_QUEUE_DRAIN_SECONDS, self._drain_write_queue)

        if self._initial_case_id is not None:
            from nthlayer_bench.screens.case_detail import CaseDetailScreen
            self.push_screen(CaseDetailScreen(self.client, self._initial_case_id))

    def format_title(self, title: str, sub_title: str) -> Content:
        """The header's text. Textual dims the subtitle; this one carries the
        connection state, which has to be readable."""
        return Content(f"{title} — {sub_title}")

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = False,
    ) -> None:
        """Show a toast as plain text. Most quote text from core, so ``markup``
        is ignored and control characters are escaped [opensrm-hqe8]."""
        super().notify(
            plain_text(message), title=one_line(title), severity=severity,
            timeout=timeout, markup=False,
        )

    def action_help_quit(self) -> None:
        """Textual's answer to ctrl+c, without the markup it puts in."""
        for key, active in self.active_bindings.items():
            if active.binding.action in ("quit", "app.quit"):
                self.notify(f"Press {key} to quit the app", title="Do you want to quit?")
                return

    def on_delivery_complete(self, event: DeliveryComplete) -> None:
        """Textual's word on a saved screenshot, without its markup."""
        if event.name == "screenshot" and event.path is not None:
            event.prevent_default()
            self.notify(f"Saved screenshot to {event.path}", title="Screenshot")

    def _show_connection(self, state: ConnectionState) -> None:
        """Put the connection state in the header every screen carries.

        It comes before the operator so a narrow terminal cuts the name, not
        the warning.
        """
        self._show_header()
        if state is ConnectionState.CONNECTED:
            # In a worker: awaited here, a slow core would hold up the app.
            self.run_worker(self._check_operator(), group="operator-check")
        self.set_class(state is ConnectionState.DEGRADED, "-core-degraded")
        self.set_class(state is ConnectionState.DISCONNECTED, "-core-disconnected")

    def _show_header(self) -> None:
        self.sub_title = f"{self._connection.state.value} · {self._operator_label}"

    async def _check_operator(self) -> None:
        if self._operator_lock.locked():
            return
        async with self._operator_lock:
            answers = self._operator_answers
            check = await check_operator(self.client, self.named_operator)
            # An a or x may have asked, and been answered, since: that is newer.
            if self._operator_answers == answers:
                self.operator_checked(check)

    def operator_checked(self, check: OperatorCheck) -> None:
        """Take core's word on who the operator is, and show it. When core did
        not say, whoever it was before stands."""
        self._operator_answers += 1
        if not check.problem:
            before, self.identity = self.identity, check.identity
            if self.identity.recorded != before.recorded:
                self._restore_notes()
            self._operator_label = _operator_label(check.identity)
        elif check.unauthorized:
            self._operator_label = "operator: not accepted by core"
        self._show_header()

    async def _poll_escalations(self) -> None:
        """Run one escalation poll and dispatch toasts for new events.

        Skip-if-locked guard: a slow core could let the 5s interval
        fire while a previous poll is still in flight. Both polls
        would see the same `_seen_ids` snapshot and dispatch the same
        toast twice. Bail early if another poll holds the lock; the
        next clean tick will pick up newer data.

        This is the one read of core that runs on every screen, so it also
        tells the connection status that core is back.
        """
        if self._escalation_lock.locked():
            return
        async with self._escalation_lock:
            try:
                escalations = await self._escalation_monitor.poll(self.client)
                for event in escalations:
                    self._notify_escalation(event)
            except Exception as exc:
                # An exception leaving a timer callback ends the app
                # [opensrm-6ec6]. No panel shows that alerts have stopped, so
                # say it, but once: this runs every few seconds.
                if not self._escalations_failing:
                    logger.exception("escalation_poll_failed")
                    self.notify(
                        f"New breaches may not be announced ({describe_exception(exc)}). Retrying.",
                        title="Breach alerts",
                        severity="error",
                    )
                self._escalations_failing = True
            else:
                if self._escalation_monitor.core_reached:
                    self._connection.check_now()
                if self._escalations_failing and self._escalation_monitor.last_poll_ok:
                    self._escalations_failing = False
                    self.notify("New breaches are announced again.", title="Breach alerts")

    def _restore_notes(self) -> None:
        """Queue the notes this operator's earlier runs could not send, say
        which cases have a draft, and what became of any that is
        given up [opensrm-09d3, opensrm-2fq3t]."""
        title = "Unsent notes"
        queued = self._from_an_earlier_run(title, self._note_store, self._write_queue.restore)
        if queued:
            self.notify(f"From an earlier run, sent once core answers: {len(queued)}.",
                        title=title)
        title = "Notes not saved"
        drafts = self._from_an_earlier_run(title, self._draft_store, self.drafts.restore)
        if drafts:
            cases = list(dict.fromkeys(draft.case_id for draft in drafts))
            more = f" and {len(cases) - 3} more" if len(cases) > 3 else ""
            self.notify(
                f"Kept from an earlier run. Open the case to send or discard them:"
                f" {', '.join(cases[:3])}{more}",
                title=title, severity="warning", timeout=LAST_WORD_SECONDS,
            )

    def _from_an_earlier_run(
        self, title: str, store: FileStore[T] | None, load: Callable[[str], LoadedNotes[T]]
    ) -> list[T]:
        """What ``load`` finds of this operator's, once they have been told
        what it gave up or could not read."""
        try:
            found = load(self.identity.recorded)
        except Exception as exc:
            logger.exception("notes_not_restored")
            self.notify(
                f"Notes from an earlier run could not be read ({describe_exception(exc)}).",
                title=title, severity="error",
            )
            return []
        if found.expired:
            lines = [f"{note.case_id}: {summarise(note.text)}" for note in found.expired[:3]]
            if len(found.expired) > 3:
                lines.append(f"and {len(found.expired) - 3} more")
            self.notify(
                f"Not sent in {store.keep_days} days, and will not be:\n" + "\n".join(lines),
                title=title, severity="warning", timeout=LAST_WORD_SECONDS,
            )
        if found.unreadable:
            self.notify(
                f"{len(found.unreadable)} could not be read, and will not be sent. Copy what you"
                f" need from it, then delete it: {found.unreadable[0]}",
                title=title, severity="error", timeout=LAST_WORD_SECONDS,
            )
        return found.notes

    async def _drain_write_queue(self) -> None:
        """Try to replay any queued operator-note submissions.

        WriteQueue.drain owns its own skip-if-locked guard, so a slow
        core won't allow concurrent drains to race the same queue. On
        successful submissions, dispatch a one-line toast so the
        operator sees the recovery confirmation; 409s ("already
        submitted on a prior attempt") drop silently to avoid toast
        spam during the recovery window.
        """
        if len(self._write_queue) == 0:
            return
        try:
            result = await self._write_queue.drain(self.client)
        except Exception:
            # The notes stay queued, and the notes panel counts them.
            logger.exception("write_queue_drain_failed")
            return
        if result.submitted > 0:
            plural = "s" if result.submitted != 1 else ""
            self.notify(
                f"Submitted {result.submitted} pending note{plural}.",
                title="Write queue",
                severity="information",
                markup=False,
            )

    def _notify_escalation(self, event: EscalationEvent) -> None:
        """Render a single escalation event as a Textual toast.

        Title carries service + severity; message carries the verdict
        summary so the operator can decide whether to navigate without
        opening the case. Severity → toast colour mapping lives in
        ``_SEVERITY_TO_TEXTUAL`` at module scope.
        """
        toast_severity = _SEVERITY_TO_TEXTUAL.get(event.severity, "information")
        title = f"{event.severity.upper()}: {event.service}"
        self.notify(
            escalation_message(event),
            title=title,
            severity=toast_severity,
            markup=False,
        )
