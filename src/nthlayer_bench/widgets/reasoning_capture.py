"""Reasoning capture panel — operator notes for a case.

Mounts in the case-detail screen's left context pane. Renders the
chronological note feed and an input field for new notes; submitting
posts an ``operator_note`` verdict to core via ``submit_operator_note``.

Bench's first write path. A note that was not saved is kept until the
operator sends or discards it: see ``_submit_failed`` for where.
"""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime, timezone
from functools import partial

from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.widgets import Input, Label, Static

from nthlayer_common.api_client import CoreAPIClient
from nthlayer_common.verdicts import Verdict

from nthlayer_bench.sre.drafts import Draft, Drafts
from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OperatorIdentity,
    note_author_label,
    operator_identity,
)
from nthlayer_bench.sre.reasoning_capture import (
    AnchorVerdictMissingError,
    CaseNotFoundError,
    CoreUnreachableError,
    NoteNotConfirmedError,
    OperatorNote,
    ReasoningCaptureError,
    build_operator_note_verdict,
    fetch_case,
    fetch_operator_notes,
    submit_operator_note,
    summarise,
)
from nthlayer_bench.sre.thresholds import describe_exception, one_line
from nthlayer_bench.sre.write_queue import WriteQueue
from nthlayer_bench.widgets.core_text import CoreText
from nthlayer_bench.widgets.polling import REFRESH_SECONDS, PollingPanel
from nthlayer_bench.widgets.ordered_input import OrderedInput

logger = logging.getLogger(__name__)


class _NotesList(VerticalScroll):
    """Down at the end does nothing. Textual would take it as scrolling away,
    and stop following new notes."""

    def action_scroll_down(self) -> None:
        if self.scroll_y < self.max_scroll_y:
            super().action_scroll_down()

    def action_page_down(self) -> None:
        if self.scroll_y < self.max_scroll_y:
            super().action_page_down()


class ReasoningCapturePanel(PollingPanel, Vertical):
    """Compact reasoning-capture panel for the case-detail left pane."""

    DEFAULT_CSS = """
    ReasoningCapturePanel {
        height: 1fr;
    }
    ReasoningCapturePanel #notes-title {
        text-style: bold;
        padding-bottom: 1;
    }
    ReasoningCapturePanel #notes-box {
        height: 1fr;
    }
    ReasoningCapturePanel #notes-list {
        /* No taller than its notes: an anchored list draws them at its end. */
        height: auto;
        max-height: 100%;
    }
    ReasoningCapturePanel #notes-list .note-line {
        padding-bottom: 1;
    }
    ReasoningCapturePanel #status {
        color: $text-muted;
    }
    ReasoningCapturePanel #error {
        color: $error;
        text-style: bold;
    }
    """

    def __init__(
        self,
        client: CoreAPIClient,
        case_id: str,
        *,
        operator: Callable[[], OperatorIdentity] = partial(operator_identity, DEFAULT_OPERATOR),
        named_operator: Callable[[], OperatorIdentity] | None = None,
        refresh_seconds: float = REFRESH_SECONDS,
        write_queue: WriteQueue | None = None,
        drafts: Drafts | None = None,
    ) -> None:
        super().__init__(refresh_seconds=refresh_seconds)
        self._client = client
        self._case_id = case_id
        # Who the operator is now: the author of a new note, and whose notes
        # read as "<name> (you)" in the feed (opensrm-ss3b). Asked each time,
        # because core may name them after the panel opened [opensrm-hz6y].
        self._operator = operator
        # Who they said they are: a draft written before core named them is
        # under that name.
        self._named_operator = named_operator or operator
        # In-flight write guard: operator double-clicking the submit
        # binding must not trigger two POSTs for the same text.
        self._submit_in_flight = False
        # Why the last submit failed; each refresh shows it again, until the
        # next submit or an emptied input. "" otherwise.
        self._submit_error = ""
        # Keeps the notes that were not saved once this panel is gone: the
        # app's, or the panel's own.
        self._drafts = drafts or Drafts()
        # The one the input holds, if any: editing the input edits it, and
        # emptying the input discards it [opensrm-2fq3t].
        self._draft: Draft | None = None
        # Those that are not in the input: shown with every error until they
        # are back there [opensrm-ga2a].
        self._unsaved: list[Draft] = []
        # The names whose earlier drafts are shown.
        self._drafts_of: set[str] = set()
        # Why drafts could not be read, as the operator was last told.
        self._drafts_error = ""
        # The lines on screen, so that a refresh touches only what changed.
        self._lines: list[str] = []
        # Most-recent successful case fetch. Cached so the panel can
        # build operator-note verdicts for the offline write queue
        # without a fresh fetch (which would itself fail when core is
        # the reason we're queuing). None until the first successful
        # refresh — first-submit-before-first-refresh falls back to
        # the live submit_operator_note path.
        self._cached_case: dict | None = None
        # Optional app-shared write queue. When None, submit failures
        # surface inline errors only (legacy Bead 7 behaviour).
        self._write_queue = write_queue

    def compose(self) -> ComposeResult:
        yield Static("Reasoning", id="notes-title", markup=False)
        with Vertical(id="notes-box"):
            yield _NotesList(id="notes-list")
        # Selected on focus, a note given back would be replaced by the first key.
        self._note_input = OrderedInput(
            placeholder="Add a note (Enter to submit)…", id="note-input", select_on_focus=False)
        yield self._note_input
        yield CoreText(id="status")
        yield CoreText(id="error")

    async def _do_refresh(self) -> None:
        self._show_drafts()
        try:
            # Fetch case + notes together. The case dict is cached for
            # the offline write-queue path; if core goes down between
            # this refresh and the next submit, the panel can still
            # build a valid operator-note verdict from the cache.
            case = await fetch_case(self._client, self._case_id)
            notes = await fetch_operator_notes(self._client, self._case_id)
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
        except ReasoningCaptureError as exc:
            self._render_error(f"Notes unavailable: {exc}")
            return
        self._cached_case = case
        await self._render_notes(notes)
        self._refresh_pending_status()

    async def _render_notes(self, notes: list[OperatorNote]) -> None:
        self._render_error(self._submit_error)
        notes_list = self.query_one("#notes-list", VerticalScroll)
        lines = [_format_note_line(note, self._operator()) for note in notes] or ["(no notes yet)"]
        labels = list(notes_list.query(Label))
        # Follow the newest note, unless the reader has scrolled away. Asked
        # each time: Textual 6's mouse wheel at the end drops the anchor, which
        # _NotesList prevents only for the keys.
        if notes_list.scroll_target_y >= notes_list.max_scroll_y:
            notes_list.anchor()
        # Changed in place: rebuilding the list would move whoever is reading
        # it [opensrm-mya5]. A queued note can land between two others; above
        # the reader, it moves the text by one note, which is left at that.
        for label, old, new in zip(labels, self._lines, lines):
            if new != old:
                label.update(new)
        for label in labels[len(lines):]:
            await label.remove()
        await notes_list.mount_all(
            Label(line, classes="note-line", markup=False) for line in lines[len(labels):]
        )
        self._lines = lines

    def _render_error(self, message: str) -> None:
        # Don't clear the input — the operator may have just typed
        # something they want to keep. Don't clear the notes list either:
        # stale notes are more useful than a blank pane during a glitch.
        self.query_one("#error", CoreText).update(self._with_unsaved(message))

    def on_input_submitted(self, event: Input.Submitted) -> None:
        """Operator pressed enter in the note input — submit the note.

        Guards: empty/whitespace-only input is never sent (no accidental
        empty-note POSTs), and brings back a note that was not saved, if
        there is one; double-submit (operator hammers
        enter) is gated by ``_submit_in_flight`` so the same text only
        crosses the network once.
        """
        text = event.value.strip()
        if not text:
            self._restore_unsaved(self.query_one("#error", CoreText))
            return
        if self._submit_in_flight:
            return
        # Set the flag synchronously here, BEFORE scheduling the task,
        # to close the check-and-set window. Textual delivers messages
        # serially via the message pump but a future change to async
        # delivery would otherwise allow two enter-presses on the same
        # tick to both observe False. _do_submit's try/finally clears it.
        self._submit_in_flight = True
        # Async submission off the event handler — Textual handlers
        # complete synchronously, so spawn a task for the network round
        # trip. Errors are caught inside _do_submit; nothing escapes.
        # The draft is taken now: a key typed next is no part of it.
        asyncio.create_task(self._do_submit(self._take_draft(text)))

    async def _do_submit(self, draft: Draft) -> None:
        text = draft.text
        status = self.query_one("#status", CoreText)
        error = self.query_one("#error", CoreText)
        status.update("Submitting…")
        self._show_submit_error(error, "")
        success = False
        held = None
        try:
            try:
                held = self._hold(draft)
                await submit_operator_note(
                    self._client, self._case_id, text,
                    author=self._operator().recorded, verdict=held,
                )
            except CaseNotFoundError:
                why = f"case {self._case_id!r} not found"
                self._submit_failed(why, draft, error, status, again=False)
                return
            except AnchorVerdictMissingError as exc:
                why = f"anchor verdict {exc} not found"
                self._submit_failed(why, draft, error, status, again=False)
                return
            except CoreUnreachableError as exc:
                # Bead 9b: instead of leaving the operator to retry by
                # hand, enqueue the note. The app-level drain timer will
                # replay it when core returns. A note already sent is
                # replayed as the same verdict, which core keeps once; one
                # that was not is built from the cached case.
                sent = exc.verdict if isinstance(exc, NoteNotConfirmedError) else None
                queued = self._enqueue_for_retry(draft, sent, error, status)
                if queued:
                    self._discard(draft)
                    self._clear_submitted(text)
                    self._restore_unsaved(error)
                    self._refresh_pending_status()
                # If we couldn't queue (no cached case yet), the inline
                # error above stays; operator can retry manually.
                return
            except ReasoningCaptureError as exc:
                self._submit_failed(str(exc), draft, error, status)
                return
            except Exception as exc:
                # The read of the case failed, before anything was sent
                # [opensrm-6ec6].
                logger.exception("note_submit_failed")
                self._submit_failed(describe_exception(exc), draft, error, status)
                return
            # Success. Refresh fires below outside the
            # finally so the in-flight flag is cleared first — otherwise
            # the immediate refresh's lock check would race with the
            # next operator submit.
            self._discard(draft)
            self._clear_submitted(text)
            self._restore_unsaved(error)
            status.update("")
            success = True
        except asyncio.CancelledError:
            # The Bench is closing: leave the note on disk for the next one.
            held = None
            raise
        finally:
            if held is not None:
                # Off the disk, unless it was queued: then it is held no more.
                self._write_queue.release(held)
            self._drafts.sending.discard(draft.id)
            # Always release the in-flight guard, on success or on any
            # error path. Symmetric with the synchronous set in
            # on_input_submitted so the next submit can proceed.
            self._submit_in_flight = False
        if success:
            await self._refresh()

    def _take_draft(self, text: str) -> Draft:
        """The draft that is about to be sent, off the panel: the one in the
        input, or a new one. Those that say the same go with it."""
        draft = self._draft or Draft(self._case_id, self._operator().recorded, text)
        draft.text = text  # the input may say more by now
        self._draft = None
        self._drafts.sending.add(draft.id)
        for same in [other for other in self._unsaved if other.text == text]:
            self._discard(same)
            self._unsaved.remove(same)
        return draft

    def _hold(self, draft: Draft) -> Verdict | None:
        """The note, built from the cached case; None when it cannot be built
        yet. While it is being sent it is on disk [opensrm-09d3]: as a queued
        note, or as a draft when it was not built or the queue's disk refused
        it. As one or the other, so that a Bench that quits meanwhile does not
        both send it and give it back."""
        verdict = self._build(draft.text)
        if verdict is not None and self._write_queue.hold(verdict, self._case_id):
            self._drafts.discard(draft)
        else:
            self._drafts.keep(draft)
        return verdict

    def _build(self, text: str) -> Verdict | None:
        if self._write_queue is None or self._cached_case is None:
            return None
        try:
            return build_operator_note_verdict(
                self._cached_case, text, author=self._operator().recorded
            )
        except (ValueError, AnchorVerdictMissingError):
            return None  # submit_operator_note reads the case again, and says why

    def _clear_submitted(self, text: str) -> None:
        """Empty the input, unless the operator typed something else while
        the note was being sent [opensrm-2ton]."""
        if self._note_input.value.strip() == text:
            self._note_input.value = ""

    def _restore_unsaved(self, error: CoreText) -> None:
        """Put the oldest note that was not saved back in a free input."""
        self._follow_input()
        if self._unsaved and not self._note_input.value.strip():
            self._draft = self._unsaved.pop(0)
            self._fill_input(self._draft.text)
            self._show_submit_error(error, (
                "This earlier note was not saved. Enter sends it; emptying the input"
                " discards it."))

    def _follow_input(self) -> None:
        """Make the draft in the input what the input now says."""
        text = self._note_input.value.strip()
        if self._draft is None or self._draft.text == text:
            return
        if text:
            self._draft.text = text
            self._draft.written_at = datetime.now(timezone.utc)
            self._drafts.keep(self._draft)
        else:
            self._discard(self._draft)
            self._draft = None

    def _discard(self, draft: Draft) -> None:
        """Done with ``draft``: say so if the next Bench will offer it again."""
        error = self._drafts.discard(draft)
        if error:
            self.app.notify(
                f"A note on {self._case_id} that you sent or discarded could not be deleted"
                f" from this machine ({error}). Your next Bench will offer it again.",
                title="Notes not saved", severity="warning",
            )

    def _show_drafts(self) -> None:
        """Give the operator back the notes on this case that were not saved,
        once for each operator: core may name them after the panel opened.
        Those that could not be read are looked for again at each refresh."""
        authors = {self._operator().recorded, self._named_operator().recorded}
        if authors == self._drafts_of:
            return
        shown = {draft.id for draft in (self._draft, *self._unsaved) if draft is not None}
        found, error = self._drafts.of_case(self._case_id, authors)
        if not error:
            self._drafts_of = authors
        elif error != self._drafts_error:
            logger.warning("drafts_not_read case_id=%s error=%s", self._case_id, error)
            self.app.notify(
                f"Notes on {self._case_id} that were not saved could not be read ({error}).",
                title="Notes not saved", severity="error",
            )
        self._drafts_error = error
        new = [draft for draft in found if draft.id not in shown]
        if new:  # else an input emptied since the last look would be filled
            self._unsaved += new
            self._restore_unsaved(self.query_one("#error", CoreText))

    def _fill_input(self, text: str) -> None:
        self._note_input.value = text
        self._note_input.cursor_position = len(text)

    def _enqueue_for_retry(
        self, draft: Draft, sent: Verdict | None, error: CoreText, status: CoreText
    ) -> bool:
        """Enqueue the note on the app's write queue: the verdict already
        ``sent``, or one built from the cached case. Returns True if queued,
        False if the panel couldn't build (no cached case yet, or build
        raised).
        """
        if self._write_queue is None or (sent is None and self._cached_case is None):
            self._submit_failed("core unreachable", draft, error, status)
            return False
        try:
            verdict = sent or build_operator_note_verdict(
                self._cached_case, draft.text, author=self._operator().recorded
            )
        except (ValueError, AnchorVerdictMissingError) as exc:
            self._submit_failed(str(exc), draft, error, status)
            return False
        self._write_queue.enqueue(verdict, self._case_id)
        # Status update is delegated to _refresh_pending_status() — the
        # caller (_do_submit) invokes it after this returns True. That
        # keeps "Pending submission(s): N" the single source of operator-
        # visible queue state; we don't write a competing message here.
        self._show_submit_error(error, "")
        return True

    def _submit_failed(
        self, why: str, draft: Draft, error: CoreText, status: CoreText, *, again: bool = True
    ) -> None:
        """Say why the note was not saved, and keep it [opensrm-ga2a]: it stays
        in the input, goes back into one emptied meanwhile, or, when the
        operator has typed something else there, is shown below the error. On
        a case closed meanwhile it waits for the case to be opened.
        ``again`` is whether trying again can help."""
        status.update("")
        self._drafts.keep(draft)
        self._follow_input()
        if not self._note_input.value.strip():
            self._fill_input(draft.text)
        message = f"Submit failed: {why}."
        if self._draft is None and self._note_input.value.strip() == draft.text:
            self._draft = draft
            message += " Note kept — try again." if again else " Note kept."
        else:
            self._unsaved.append(draft)
        self._show_submit_error(error, message)
        if not self.is_attached:
            self.app.notify(
                f"A note on {self._case_id} was not saved: {why}. Open the case again to"
                f" send or discard it.{_lost_on_quitting(draft.store_error)}",
                title="Notes not saved", severity="error",
            )

    def _show_submit_error(self, error: CoreText, message: str) -> None:
        """Say how the last submit failed, or that an earlier note is back in
        the input; "" for neither.

        ``error`` is passed in, and the input held, because the panel may have
        closed since the submit began: a query would find neither."""
        self._submit_error = message
        error.update(self._with_unsaved(message))

    def _with_unsaved(self, message: str) -> str:
        """``message``, and the notes that were not saved: the start of the
        first two and a count, so that they leave room for the list. Then how
        to get one back, and whether quitting now would lose any."""
        lines = [message]
        lines += [f"This note was not saved: {summarise(note.text)}" for note in self._unsaved[:2]]
        if len(self._unsaved) > 2:
            lines.append(f"Not saved either: {len(self._unsaved) - 2} more")
        if self._unsaved:
            lines.append("Enter in an empty input brings back the oldest.")
        lines.append(_lost_on_quitting(self._store_error()).strip())
        return "\n".join(line for line in lines if line)

    def _store_error(self) -> str:
        """Why some draft here would not outlive the Bench; "" if all would."""
        return next((draft.store_error for draft in (self._draft, *self._unsaved)
                     if draft is not None and draft.store_error), "")

    def on_input_changed(self, event: Input.Changed) -> None:
        # The input as it is now: a failed submit may have refilled it since.
        before = self._store_error()
        self._follow_input()
        empty = not self._note_input.value.strip()
        if (empty and self._submit_error) or self._store_error() != before:
            self._show_submit_error(
                self.query_one("#error", CoreText), "" if empty else self._submit_error)

    def _refresh_pending_status(self) -> None:
        """Update the status line with the current queued-write count.

        Called after each refresh and each successful enqueue. When the
        queue is empty (drain succeeded or no queue configured), status
        clears. Operator sees a live "N pending" counter so they know
        not to manually retype a note that's already queued.
        """
        if self._write_queue is None:
            return
        pending = len(self._write_queue)
        status = self.query_one("#status", CoreText)
        if pending == 0:
            # Only clear when the current message was set by *this*
            # method (i.e. starts with "Pending"). Other writers may
            # have set a transient status like "Submitting…" that we
            # shouldn't wipe — they own their own clear-on-completion.
            # Coupled to the invariant that all writers in this widget
            # call status.update() with plain strings (no Rich
            # renderables), so str(content) round-trips reliably.
            current = str(status.content)
            if current.startswith("Pending"):
                status.update("")
        else:
            plural = "s" if pending != 1 else ""
            error = self._write_queue.last_error
            why = f" ({error})" if error else ""
            lost = self._write_queue.store_error
            keep = f".{_lost_on_quitting(lost)}" if lost else ""
            status.update(f"Pending submission{plural}: {pending}{why}{keep}")


def _lost_on_quitting(store_error: str) -> str:
    return f" Not saved on this machine ({store_error}): lost if you quit now." if store_error else ""


def _format_note_line(note: OperatorNote, own: OperatorIdentity) -> str:
    # One line: a line break in a note must not look like another note.
    return one_line(f"[{note.created_at}] {note_author_label(note.author, own)}: {note.text}")
