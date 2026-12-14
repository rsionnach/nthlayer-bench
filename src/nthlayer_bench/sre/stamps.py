"""Reading the ``created_at`` stamps core returns, one way for every sre
module [opensrm-1cg0].

Pure: no I/O and no Textual.
"""
from __future__ import annotations

from datetime import datetime, timezone

# Sorts before every real stamp: where a stamp cannot be read, its row is
# the oldest.
UNDATED = datetime.min.replace(tzinfo=timezone.utc)


def parse_stamp(raw: object) -> datetime | None:
    """``raw`` as an aware datetime, or None when it is not an ISO 8601
    string. A naive stamp is read as UTC (core and the workers write aware
    ones); a trailing ``Z`` is UTC (``fromisoformat`` reads it since Python
    3.11, this package's floor)."""
    if not isinstance(raw, str):
        return None
    try:
        stamp = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return stamp


__all__ = ["UNDATED", "parse_stamp"]
