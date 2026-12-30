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
    store_error: str = field(default="", compare=False)


class DraftStore(FileStore[Draft]):
    """Drafts on disk."""

    def remove(self, draft: Draft) -> None:
        """Forget a draft; one that is not there is no error. Raises ``OSError``."""
        self._path(*self._name(draft)).unlink(missing_ok=True)

    def _name(self, item: Draft) -> tuple[str, str]:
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
        # By id, those that are not on disk as they are now.
        self._unstored: dict[str, Draft] = {}
        # Ids sent or discarded: their files may not have gone.
        self._gone: set[str] = set()
        # Ids a panel is sending: not for another panel to offer meanwhile.
        self.sending: set[str] = set()

    def keep(self, draft: Draft) -> None:
        """Keep ``draft`` as it is now."""
        self._gone.discard(draft.id)
        error = self._no_store_reason
        if self._store is not None:
            error = ""
            try:
                self._store.save(draft)
            except Exception as exc:  # noqa: BLE001 — it is still kept here
                # Without the path: a temporary file's is another each time.
                error = getattr(exc, "strerror", None) or describe_exception(exc)
                if error != draft.store_error:
                    logger.warning(
                        "draft_not_stored id=%s error=%s", draft.id, describe_exception(exc))
        draft.store_error = error
        if self._store is None or error:
            self._unstored[draft.id] = draft
        else:
            self._unstored.pop(draft.id, None)

    def discard(self, draft: Draft) -> None:
        """Core has the note, or the operator does not want it."""
        self._unstored.pop(draft.id, None)
        self._gone.add(draft.id)
        if self._store is None:
            return
        try:
            self._store.remove(draft)
        except Exception as exc:  # noqa: BLE001 — it is not offered again in this run
            logger.warning("draft_not_removed id=%s error=%s", draft.id, describe_exception(exc))

    def of_case(self, case_id: str, author: str) -> list[Draft]:
        """``author``'s drafts on a case, oldest first, but for any being
        sent. Raises ``OSError`` when the store cannot be read."""
        drafts = list(self._unstored.values())
        if self._store is not None:
            drafts += self._store.read(author, _now(), known=self._unstored.keys()).notes
        return sorted(
            (draft for draft in drafts
             if (draft.case_id, draft.author) == (case_id, author)
             and draft.id not in self._gone | self.sending),
            key=lambda draft: draft.written_at,
        )

    def restore(self, author: str) -> LoadedNotes[Draft]:
        """What an earlier run left of ``author``'s, giving up the old ones.
        Raises ``OSError`` when the store cannot be read."""
        if self._store is None:
            return LoadedNotes()
        return self._store.load(author, _now(), known=self._gone | self.sending)


__all__ = ["Draft", "DraftStore", "Drafts"]
