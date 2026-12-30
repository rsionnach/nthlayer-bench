"""Regenerates notes_1_17_0/ with the released Bench 1.17.0 [opensrm-2fq3t].

Not collected by pytest. The Bench must go on finding the notes that a released
one left on disk, so the file and its directory are written by that release, not
by the code under test. From the repo's root, in a directory without a
``nthlayer_bench`` of its own on the path:

    uv run --isolated --no-project --with nthlayer-bench==1.17.0 \\
        python -I tests/fixtures/generate_stored_note.py

It is ``alice``'s note for ``http://core:8000`` on ``case-1``.
"""
import shutil
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

from nthlayer_bench.sre.note_store import NoteStore, StoredNote
from nthlayer_bench.sre.reasoning_capture import build_operator_note_verdict

assert version("nthlayer-bench") == "1.17.0"

root = Path(__file__).parent / "notes_1_17_0"
shutil.rmtree(root, ignore_errors=True)
case = {"id": "case-1", "service": "fraud-detect", "underlying_verdict": "vrd-anchor"}
NoteStore(root, "http://core:8000").save(StoredNote(
    build_operator_note_verdict(case, "looks like the deploy", author="alice"),
    "case-1", datetime(2026, 12, 30, 12, tzinfo=timezone.utc)))
