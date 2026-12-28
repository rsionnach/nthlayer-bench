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
    """``raw`` as a UTC datetime, or None when it is not an ISO 8601
    string. A naive stamp is read as UTC (core and the workers write aware
    ones); a trailing ``Z`` is UTC (``fromisoformat`` reads it since Python
    3.11, this package's floor)."""
    if not isinstance(raw, str):
        return None
    try:
        stamp = datetime.fromisoformat(raw)
        if stamp.tzinfo is None:
            return stamp.replace(tzinfo=timezone.utc)
        return stamp.astimezone(timezone.utc)
    except (ValueError, OverflowError):  # in UTC, before year 1 or after 9999
        return None


__all__ = ["UNDATED", "parse_stamp"]
