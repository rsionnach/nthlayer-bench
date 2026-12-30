"""Write queue — defer operator-note submissions across core outages.

The reasoning-capture panel (Bead 7) submits operator notes
synchronously: a connection failure surfaces an inline error and keeps
the operator's text in the input for manual retry. That's adequate for
brief network blips but loses ergonomics during a longer outage —
the operator types a note, sees an error, and has to remember to
re-submit later.

This module backs a write queue on :class:`BenchApp`:

- The panel calls :meth:`WriteQueue.enqueue` with a pre-built
  :class:`Verdict` when it sees :class:`CoreUnreachableError` from a
  synchronous submit: the one already sent if core did not confirm it,
  else one built from the panel's cached case data.
- An app-level drain timer calls :meth:`WriteQueue.drain` every 5s.
  Each pending verdict is replayed, up to the first answer that says core
  cannot take any now; success and 409 (already accepted) both drop the
  entry, other errors keep it queued.
- Verdicts are built once, before the first send, so the ID is stable
  across replays — letting core return 409 cleanly on the duplicate
  rather than a queued note appearing twice in the audit trail.

With a :class:`NoteStore` the queue outlives the Bench [opensrm-09d3]: each
note is on disk from before it is first sent (:meth:`WriteQueue.hold`) until
core has it, or refuses it there and then, when the panel gives it back to the
operator. One refused on a replay stays queued. :meth:`WriteQueue.restore`
takes back what an earlier run left. A disk that fails costs only that: the
note stays queued in memory, and :attr:`WriteQueue.store_error` says so.

Spec: opensrm-81rn.1 acceptance gap — write queue with 409 conflict
detection.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import datetime, timezone

from nthlayer_common.api_client import CoreAPIClient
from nthlayer_common.verdicts import Verdict

from nthlayer_bench.sre.note_store import LoadedNotes, NoteStore, StoredNote
from nthlayer_bench.sre.reasoning_capture import submit_operator_note_verdict
from nthlayer_bench.sre.thresholds import describe_exception, short_reason

logger = logging.getLogger(__name__)


# No connection, or a status the client retries (_TRANSIENT_CODES in common's
# api_client): about core, not about one note. A 500 may be about the note.
_CORE_CANNOT_ANSWER = frozenset({0, 429, 502, 503, 504})


@dataclass
class PendingNote:
    """One queued operator note awaiting submission."""

    verdict: Verdict
    case_id: str
    # Its age decides when the note store gives it up.
    enqueued_at: datetime
    # Why the last replay did not store it; "" before the first.
    last_error: str = ""
    # Why it is not on disk; "" when it is.
    store_error: str = ""


@dataclass
class DrainResult:
    """Outcome of one drain cycle, for app-level UX (toast counts,
    status-line display)."""

    submitted: int = 0       # succeeded outright (201 Created)
    duplicates: int = 0      # core returned 409, dropped from queue
    remaining: int = 0       # still queued after this cycle


class WriteQueue:
    """FIFO of pending operator-note submissions, kept on disk too when there
    is a ``store``. ``no_store_reason`` is what to tell the operator
    when there is none."""

    def __init__(self, store: NoteStore | None = None, *, no_store_reason: str = "") -> None:
        self._pending: list[PendingNote] = []
        self._store = store
        self._no_store_reason = no_store_reason
        # By id, the notes that a panel is sending: on disk, not yet queued.
        self._held: dict[str, PendingNote] = {}
        # Lock against concurrent drains (the 5s app-level interval
        # could fire while a previous drain is still in flight on a
        # slow core). Same skip-if-locked pattern as the bench panels.
        self._drain_lock = asyncio.Lock()

    def __len__(self) -> int:
        return len(self._pending)

    def enqueue(self, verdict: Verdict, case_id: str) -> None:
        """Append a pre-built verdict to the queue. Caller has already
        constructed the verdict (giving it a stable ID), so a queued
        retry submits the same ID core saw on any prior attempt."""
        if verdict.id not in self._held:
            self.hold(verdict, case_id)
        self._pending.append(self._held.pop(verdict.id))

    def hold(self, verdict: Verdict, case_id: str) -> bool:
        """Keep a note on disk while the caller sends it, which can take
        minutes when core hangs: the operator may quit meanwhile. End it with
        :meth:`enqueue` or :meth:`release`. Returns whether it is on disk."""
        item = PendingNote(verdict, case_id, datetime.now(timezone.utc))
        self._held[verdict.id] = item
        self._save(item)
        return self._store is not None and not item.store_error

    def release(self, verdict: Verdict) -> None:
        """Core has a held note, or refused it: forget it. Does nothing to one
        that was queued meanwhile."""
        if self._held.pop(verdict.id, None) is not None:
            self._forget(verdict)

    def restore(self, author: str) -> LoadedNotes:
        """Queue the notes by ``author`` that an earlier run left on disk.
        Returns what was found, leaving alone those already queued or held.
        Raises ``OSError`` when the store cannot be read."""
        if self._store is None:
            return LoadedNotes()
        known = {*self._held, *(item.verdict.id for item in self._pending)}
        loaded = self._store.load(author, datetime.now(timezone.utc), known)
        self._pending.extend(
            PendingNote(note.verdict, note.case_id, note.enqueued_at) for note in loaded.notes
        )
        return loaded

    def _save(self, item: PendingNote) -> None:
        if self._store is None:
            item.store_error = self._no_store_reason
            return
        try:
            self._store.save(StoredNote(item.verdict, item.case_id, item.enqueued_at))
        except Exception as exc:  # noqa: BLE001 — it is still queued in memory
            # Without the path: a temporary file's is another each time.
            error = getattr(exc, "strerror", None) or describe_exception(exc)
            if error != item.store_error:
                logger.warning(
                    "note_not_stored verdict_id=%s error=%s", item.verdict.id, describe_exception(exc)
                )
            item.store_error = error
        else:
            item.store_error = ""

    def _forget(self, verdict: Verdict) -> None:
        if self._store is None:
            return
        try:
            self._store.remove(verdict)
        except Exception as exc:  # noqa: BLE001 — sent again, it is a duplicate
            logger.warning(
                "note_file_not_removed verdict_id=%s error=%s", verdict.id, describe_exception(exc)
            )

    @property
    def last_error(self) -> str:
        """Why the oldest queued note is still here; "" if not yet known."""
        return self._pending[0].last_error if self._pending else ""

    @property
    def store_error(self) -> str:
        """Why some queued note would not outlive the Bench; "" if all would."""
        return next((item.store_error for item in self._pending if item.store_error), "")

    def _kept(self, item: PendingNote, error: str) -> None:
        # A drain runs every few seconds: log a failure once, not each time.
        if error != item.last_error:
            logger.warning("write_queue_note_kept verdict_id=%s error=%s", item.verdict.id, error)
        item.last_error = error

    def pending(self) -> list[PendingNote]:
        """Snapshot of currently queued items. Returned list is a
        defensive copy — mutating it doesn't affect the queue."""
        return list(self._pending)

    async def drain(self, client: CoreAPIClient) -> DrainResult:
        """Replay all pending submissions. Drops succeeded and
        409-duplicate entries from the queue; keeps transient failures
        for the next drain cycle.

        Stops at the first answer that says core cannot take any note now
        [opensrm-055e]. The client has retried for seconds by then, and
        would again for each note behind it, holding up the next pass.

        Skip-if-locked: a concurrent drain (slow core + 5s tick)
        returns an immediate empty result rather than racing the
        original drain on the same queue.
        """
        if self._drain_lock.locked():
            return DrainResult(remaining=len(self._pending))

        async with self._drain_lock:
            if not self._pending:
                return DrainResult()

            for item in self._pending:
                if item.store_error:
                    self._save(item)  # the disk may take it now

            submitted = 0
            duplicates = 0
            still_pending: list[PendingNote] = []

            for tried, item in enumerate(self._pending, start=1):
                try:
                    result = await submit_operator_note_verdict(client, item.verdict)
                except Exception as exc:  # noqa: BLE001 — never let drain crash
                    # Defensive: any unexpected exception keeps the item
                    # queued so it can be replayed on the next cycle. The
                    # operator's note isn't lost.
                    self._kept(item, describe_exception(exc))
                    still_pending.append(item)
                    continue

                if result.ok:
                    submitted += 1
                    self._forget(item.verdict)
                    continue
                if result.status_code == 409:
                    # Already accepted on a prior attempt — drop from
                    # the queue cleanly. This is the load-bearing case
                    # for stable verdict IDs at enqueue time.
                    duplicates += 1
                    self._forget(item.verdict)
                    continue
                # Anything else (status=0 / 5xx / 4xx other than 409):
                # keep queued for the next drain. v1.5 doesn't try to
                # distinguish permanent 4xx from transient 5xx.
                if result.status_code == 0:
                    reason = "core unreachable"
                else:
                    # The status first: a gateway's error can be a whole page.
                    reason = short_reason(f"status={result.status_code}: {result.error}")
                self._kept(item, reason)
                still_pending.append(item)
                if result.status_code in _CORE_CANNOT_ANSWER:
                    # Notes queued while this one was being sent included.
                    still_pending.extend(self._pending[tried:])
                    break

            self._pending = still_pending
            return DrainResult(
                submitted=submitted,
                duplicates=duplicates,
                remaining=len(self._pending),
            )


__all__ = ["DrainResult", "PendingNote", "WriteQueue"]
