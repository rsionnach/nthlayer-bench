"""Unsent operator notes on disk, so that they outlive the Bench [opensrm-09d3].

One small JSON file per note, removed once core has the note. Several Benches
may share a directory without a lock: none rewrites a file another wrote, and
two that send the same note send it under one id, which core keeps once.

A note belongs to the core it was written for and to its author. The next
Bench takes back only those of its own core and operator: core records who
sent a note beside its author, so another operator's Bench must not send it.

The files hold what the operator typed, in plain text, so only the account the
Bench runs under can read them.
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

from nthlayer_common.verdicts import Verdict
from nthlayer_common.verdicts.serialise import from_dict, to_dict

from nthlayer_bench.sre.thresholds import describe_exception

logger = logging.getLogger(__name__)

DEFAULT_KEEP_DAYS = 7
# How old a temporary file must be to be no write in progress.
_ABANDONED_SECONDS = 24 * 60 * 60


@dataclass(frozen=True)
class StoredNote:
    """One note as it was put on disk."""

    verdict: Verdict
    case_id: str
    enqueued_at: datetime


@dataclass
class LoadedNotes:
    """What an operator's directory held."""

    # To be sent, oldest first.
    notes: list[StoredNote] = field(default_factory=list)
    # Older than the store keeps them: this load gave them up.
    expired: list[StoredNote] = field(default_factory=list)
    # Files that hold no note this Bench can read. They are left where they are.
    unreadable: list[Path] = field(default_factory=list)


def default_notes_dir(environ: Mapping[str, str]) -> Path:
    """Where unsent notes go: the XDG state directory, which is for data that
    should outlive a restart but is no configuration.

    Raises ``RuntimeError`` when there is none and no home directory either.
    """
    state = Path(environ.get("XDG_STATE_HOME", ""))
    # The XDG specification: a relative path is invalid, and is ignored.
    if not state.is_absolute():
        state = Path.home() / ".local" / "state"
    return state / "nthlayer-bench" / "notes"


class NoteStore:
    """The unsent notes for one core, in a directory per author."""

    def __init__(self, root: Path, core_url: str, *, keep_days: int = DEFAULT_KEEP_DAYS) -> None:
        self._root = root
        self._core_url = core_url.rstrip("/")
        self.keep_days = keep_days

    def directory(self, author: str) -> Path:
        """``author``'s notes for this core. Hashed: neither a URL nor a name
        is a safe directory name. Stripped, as a note's author is."""
        key = json.dumps([self._core_url, author.strip()])
        return self._root / hashlib.sha256(key.encode()).hexdigest()[:32]

    def _path(self, verdict: Verdict) -> Path:
        return self.directory(verdict.metadata.custom["author"]) / f"{verdict.id}.json"

    def save(self, note: StoredNote) -> None:
        """Write ``note``, whole or not at all. Raises ``OSError``."""
        path = self._path(note.verdict)
        self._root.mkdir(mode=0o700, parents=True, exist_ok=True)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        text = json.dumps({
            "case_id": note.case_id,
            "enqueued_at": note.enqueued_at.isoformat(),
            "verdict": to_dict(note.verdict),
        }, indent=2)
        # mkstemp's file is readable by its owner only.
        handle, temporary = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as file:
                file.write(text)
            os.replace(temporary, path)
        except BaseException:
            os.unlink(temporary)
            raise

    def remove(self, verdict: Verdict) -> None:
        """Forget a note; one that is not there is no error. Raises ``OSError``."""
        self._path(verdict).unlink(missing_ok=True)

    def load(self, author: str, now: datetime, known: Collection[str] = ()) -> LoadedNotes:
        """``author``'s notes for this core, but for the ids in ``known``.
        Deletes those older than ``keep_days``. Raises ``OSError`` when the
        directory cannot be read."""
        loaded = LoadedNotes()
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
                note = self._read(path)
            except FileNotFoundError:
                continue  # another Bench has just sent it
            except Exception as exc:  # noqa: BLE001 — a file may hold anything
                logger.warning("note_file_unreadable path=%s error=%s", path, describe_exception(exc))
                loaded.unreadable.append(path)
                continue
            if now - note.enqueued_at <= timedelta(days=self.keep_days):
                loaded.notes.append(note)
                continue
            logger.warning("note_expired verdict_id=%s case_id=%s", note.verdict.id, note.case_id)
            loaded.expired.append(note)
            self._unlink(path)
        loaded.notes.sort(key=lambda note: note.enqueued_at)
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

    def _read(self, path: Path) -> StoredNote:
        data = json.loads(path.read_text(encoding="utf-8"))
        note = StoredNote(
            verdict=from_dict(data["verdict"]),
            case_id=data["case_id"],
            enqueued_at=datetime.fromisoformat(data["enqueued_at"]),
        )
        if note.enqueued_at.utcoffset() is None:
            raise ValueError("enqueued_at has no time zone")
        if not isinstance(note.case_id, str) or not isinstance(note.verdict.judgment.reasoning, str):
            raise ValueError("its case or its text is not a string")
        # Else it could not be removed once sent.
        if self._path(note.verdict) != path:
            raise ValueError("the file is not where its note belongs")
        return note


__all__ = ["DEFAULT_KEEP_DAYS", "LoadedNotes", "NoteStore", "StoredNote", "default_notes_dir"]
