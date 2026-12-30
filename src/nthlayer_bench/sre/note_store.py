"""Unsent operator notes on disk, so that they outlive the Bench [opensrm-09d3].

One small JSON file per note, removed once core has the note. Several Benches
may share a directory without a lock: none rewrites a file another wrote, and
two that send the same note send it under one id, which core keeps once.

A note belongs to the core it was written for and to its author. The next
Bench takes back only those of its own core and operator: core records who
sent a note beside its author, so another operator's Bench must not send it.

The files hold what the operator typed, in plain text, so only the account the
Bench runs under can read them.

:class:`FileStore` is the part that knows nothing of queued notes; the drafts
of ``drafts.py`` are kept by it too.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import tempfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Generic, Protocol, TypeVar

from nthlayer_common.verdicts import Verdict
from nthlayer_common.verdicts.serialise import from_dict, to_dict

from nthlayer_bench.sre.thresholds import describe_exception

logger = logging.getLogger(__name__)

DEFAULT_KEEP_DAYS = 7
# How old a temporary file must be to be no write in progress.
_ABANDONED_SECONDS = 24 * 60 * 60


class _Stored(Protocol):
    """What the store reads of an item itself; the rest it asks a subclass."""

    @property
    def case_id(self) -> str: ...

    @property
    def text(self) -> str: ...


T = TypeVar("T", bound=_Stored)


@dataclass(frozen=True)
class StoredNote:
    """One note as it was put on disk."""

    verdict: Verdict
    case_id: str
    enqueued_at: datetime

    @property
    def text(self) -> str:
        return self.verdict.judgment.reasoning


@dataclass
class LoadedNotes(Generic[T]):
    """What an operator's directory held."""

    # Oldest first.
    notes: list[T] = field(default_factory=list)
    # Older than the store keeps them: this load gave them up.
    expired: list[T] = field(default_factory=list)
    # Files that hold no note this Bench can read. They are left where they are.
    unreadable: list[Path] = field(default_factory=list)


def default_state_dir(environ: Mapping[str, str]) -> Path:
    """Where the Bench keeps notes: in the XDG state directory, which is for
    data that should outlive a restart but is no configuration.

    Raises ``RuntimeError`` when there is none and no home directory either.
    """
    state = Path(environ.get("XDG_STATE_HOME", ""))
    # The XDG specification: a relative path is invalid, and is ignored.
    if not state.is_absolute():
        state = Path.home() / ".local" / "state"
    return state / "nthlayer-bench"


class FileStore(Generic[T]):
    """Items for one core, a file each, in a directory per author. A subclass
    says what an item is."""

    def __init__(self, root: Path, core_url: str, *, keep_days: int = DEFAULT_KEEP_DAYS) -> None:
        self._root = root
        self._core_url = core_url.rstrip("/")
        self.keep_days = keep_days

    def directory(self, author: str) -> Path:
        """``author``'s items for this core. Hashed: neither a URL nor a name
        is a safe directory name. Stripped, as a note's author is."""
        key = json.dumps([self._core_url, author.strip()])
        return self._root / hashlib.sha256(key.encode()).hexdigest()[:32]

    def _key(self, item: T) -> tuple[str, str]:
        """``item``'s author and id: where its file goes."""
        raise NotImplementedError

    def _written_at(self, item: T) -> datetime:
        raise NotImplementedError

    def _to_json(self, item: T) -> dict:
        raise NotImplementedError

    def _from_json(self, data: dict) -> T:
        """Raises any exception when ``data`` is no item."""
        raise NotImplementedError

    def _path(self, author: str, item_id: str) -> Path:
        return self.directory(author) / f"{item_id}.json"

    def save(self, item: T) -> None:
        """Write ``item``, whole or not at all. Raises ``OSError``."""
        path = self._path(*self._key(item))
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        text = json.dumps(self._to_json(item), indent=2)
        # mkstemp's file is readable by its owner only.
        handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(text)
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise

    def load(self, author: str, now: datetime, known: Collection[str] = ()) -> LoadedNotes[T]:
        """``author``'s items for this core, but for the ids in ``known``.
        Deletes those older than ``keep_days``. Raises ``OSError`` when the
        directory cannot be read."""
        loaded = self.read(author, now, known)
        oldest = now - timedelta(days=self.keep_days)
        loaded.expired = [item for item in loaded.notes if self._written_at(item) < oldest]
        loaded.notes = [item for item in loaded.notes if self._written_at(item) >= oldest]
        for item in loaded.expired:
            path = self._path(*self._key(item))
            logger.warning("note_expired path=%s case_id=%s", path, item.case_id)
            self._unlink(path)
        return loaded

    def read(self, author: str, now: datetime, known: Collection[str] = ()) -> LoadedNotes[T]:
        """As :meth:`load`, but gives up none for its age."""
        loaded: LoadedNotes[T] = LoadedNotes()
        try:
            names = sorted(os.listdir(self.directory(author)))
        except FileNotFoundError:
            return loaded
        for name in names:
            path = self.directory(author) / name
            if name.endswith(".tmp"):
                self._remove_abandoned(path, now)
            if not name.endswith(".json") or name.removesuffix(".json") in known:
                continue
            try:
                loaded.notes.append(self._read(path))
            except FileNotFoundError:
                continue  # another Bench has just sent it
            except Exception as exc:  # noqa: BLE001 — a file may hold anything
                logger.warning("note_file_unreadable path=%s error=%s", path, describe_exception(exc))
                loaded.unreadable.append(path)
        loaded.notes.sort(key=self._written_at)
        return loaded

    def _unlink(self, path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning("note_file_not_removed path=%s error=%s", path, describe_exception(exc))

    def _remove_abandoned(self, path: Path, now: datetime) -> None:
        """Delete what a Bench killed while writing a note left behind."""
        try:
            age = now.timestamp() - path.stat().st_mtime
        except FileNotFoundError:
            return  # renamed meanwhile: it was a write in progress
        if age > _ABANDONED_SECONDS:
            self._unlink(path)

    def _read(self, path: Path) -> T:
        item = self._from_json(json.loads(path.read_text(encoding="utf-8")))
        if self._written_at(item).utcoffset() is None:
            raise ValueError("its time has no time zone")
        if not isinstance(item.case_id, str) or not isinstance(item.text, str):
            raise ValueError("its case or its text is not a string")
        # Else it could not be removed once sent.
        if self._path(*self._key(item)) != path:
            raise ValueError("the file is not where its note belongs")
        return item


class NoteStore(FileStore[StoredNote]):
    """The notes core has not taken yet, each as the verdict to send."""

    def remove(self, verdict: Verdict) -> None:
        """Forget a note; one that is not there is no error. Raises ``OSError``."""
        self._path(*self._verdict_key(verdict)).unlink(missing_ok=True)

    def _verdict_key(self, verdict: Verdict) -> tuple[str, str]:
        return verdict.metadata.custom["author"], verdict.id

    def _key(self, item: StoredNote) -> tuple[str, str]:
        return self._verdict_key(item.verdict)

    def _written_at(self, item: StoredNote) -> datetime:
        return item.enqueued_at

    def _to_json(self, item: StoredNote) -> dict:
        return {
            "case_id": item.case_id,
            "enqueued_at": item.enqueued_at.isoformat(),
            "verdict": to_dict(item.verdict),
        }

    def _from_json(self, data: dict) -> StoredNote:
        return StoredNote(
            verdict=from_dict(data["verdict"]),
            case_id=data["case_id"],
            enqueued_at=datetime.fromisoformat(data["enqueued_at"]),
        )


__all__ = [
    "DEFAULT_KEEP_DAYS", "FileStore", "LoadedNotes", "NoteStore", "StoredNote", "default_state_dir",
]
