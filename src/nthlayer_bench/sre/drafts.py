"""Notes the operator submitted and core did not take [opensrm-2fq3t].

Core refused the note, or the case could not be read to build it. The notes
panel gives it back to the operator, and this keeps it until they send it or
empty the input: across leaving the case, and, with a :class:`DraftStore`,
across a restart.

A draft is not a queued note (``write_queue.py``). Nothing here sends one, and
it holds no verdict that could be sent: only the operator submits it again.
"""
from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime, timezone

from nthlayer_bench.sre.note_store import FileStore, LoadedNotes
from nthlayer_bench.sre.thresholds import describe_exception

logger = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class Draft:
    """One note to send again or discard."""

    case_id: str
    # Whose it is, as core would record them.
    author: str
    text: str
    # When its text last changed.
    written_at: datetime = field(default_factory=_now)
    id: str = field(default_factory=lambda: uuid.uuid4().hex)
    # Why it is not on disk; "" when it is.
    store_error: str = ""


class DraftStore(FileStore[Draft]):
    """Drafts on disk."""

    def remove(self, draft: Draft) -> None:
        """Forget a draft; one that is not there is no error. Raises ``OSError``."""
        self._path(*self._key(draft)).unlink(missing_ok=True)

    def _key(self, item: Draft) -> tuple[str, str]:
        return item.author, item.id

    def _written_at(self, item: Draft) -> datetime:
        return item.written_at

    def _to_json(self, item: Draft) -> dict:
        return {
            "id": item.id,
            "case_id": item.case_id,
            "author": item.author,
            "written_at": item.written_at.isoformat(),
            "text": item.text,
        }

    def _from_json(self, data: dict) -> Draft:
        return Draft(
            case_id=data["case_id"],
            author=data["author"],
            text=data["text"],
            written_at=datetime.fromisoformat(data["written_at"]),
            id=data["id"],
        )


class Drafts:
    """The drafts of one run of the Bench, kept on disk when there is a
    ``store``. ``no_store_reason`` is what to tell the operator when there is
    none. A disk that fails costs only the restart: the draft stays here."""

    def __init__(self, store: DraftStore | None = None, *, no_store_reason: str = "") -> None:
        self._store = store
        self._no_store_reason = no_store_reason
        # A draft is offered when it is in _unstored or read from the store,
        # and is neither _gone nor being sent. _on_disk and _seen only spare a
        # pointless removal, and news of a draft this run knows.
        # By id, those that are not on disk as they are now.
        self._unstored: dict[str, Draft] = {}
        # Ids that have a file, as far as this run knows.
        self._on_disk: set[str] = set()
        # Ids sent or discarded: their files may not have gone.
        self._gone: set[str] = set()
        # Ids a panel is sending: not for another panel to offer meanwhile.
        self.sending: set[str] = set()
        # Ids this run has had to do with: no news from an earlier one.
        self._seen: set[str] = set()

    def keep(self, draft: Draft) -> None:
        """Keep ``draft`` as it is now."""
        self._seen.add(draft.id)
        self._gone.discard(draft.id)
        self._unstored[draft.id] = draft
        if self._store is None:
            draft.store_error = self._no_store_reason
            return
        try:
            self._store.save(draft)
        except Exception as exc:  # noqa: BLE001 — it is still kept here
            # Without the path: a temporary file's is another each time.
            error = getattr(exc, "strerror", None) or describe_exception(exc)
            if error != draft.store_error:
                logger.warning("draft_not_stored id=%s error=%s", draft.id, describe_exception(exc))
            draft.store_error = error
        else:
            draft.store_error = ""
            self._on_disk.add(draft.id)
            del self._unstored[draft.id]

    def discard(self, draft: Draft) -> str:
        """Core has the note, or the operator does not want it. Returns why its
        file is still there, for the next run to offer; "" when it is not."""
        self._seen.add(draft.id)
        self._gone.add(draft.id)
        if self._store is None or draft.id not in self._on_disk:
            return ""
        try:
            self._store.remove(draft)
        except Exception as exc:  # noqa: BLE001 — it is not offered again in this run
            logger.warning("draft_not_removed id=%s error=%s", draft.id, describe_exception(exc))
            return describe_exception(exc)
        self._on_disk.discard(draft.id)
        return ""

    def of_case(self, case_id: str, authors: Iterable[str]) -> tuple[list[Draft], str]:
        """The drafts by ``authors`` on a case, oldest first, but for any being
        sent; and why some could not be read, "" when all were."""
        authors, error = set(authors), ""
        drafts = [draft for draft in self._unstored.values() if draft.author in authors]
        if self._store is not None:
            for author in authors:
                try:
                    read = self._store.read(author, _now(), known=self._unstored.keys()).notes
                    self._on_disk.update(draft.id for draft in read)
                    drafts += read
                except Exception as exc:  # noqa: BLE001 — the others are still offered
                    error = describe_exception(exc)
        drafts = [draft for draft in drafts
                  if draft.case_id == case_id and draft.id not in self._gone | self.sending]
        self._seen.update(draft.id for draft in drafts)
        return sorted(drafts, key=lambda draft: draft.written_at), error

    def restore(self, author: str) -> LoadedNotes[Draft]:
        """What an earlier run left of ``author``'s and this one has not seen
        yet, giving up the old ones. Raises ``OSError`` when the store cannot
        be read."""
        if self._store is None:
            return LoadedNotes()
        found = self._store.load(author, _now(), known=self._seen)
        self._seen.update(draft.id for draft in found.notes)
        return found


__all__ = ["Draft", "DraftStore", "Drafts"]
