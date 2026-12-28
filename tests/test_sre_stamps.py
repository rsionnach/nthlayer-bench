"""Tests for ``nthlayer_bench.sre.stamps`` (opensrm-1cg0).

Core and the workers write aware ISO 8601 stamps
(``datetime.now(UTC).isoformat()``, workers measure/thresholds/phase.py);
the ``Z``, naive and unreadable shapes are the defensive ones.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone

import pytest

from nthlayer_bench.sre.stamps import UNDATED, parse_stamp

INSTANT = datetime(2026, 12, 12, 10, 15, tzinfo=UTC)


@pytest.mark.parametrize("raw", [
    "2026-12-12T10:15:00+00:00",        # the producer's shape
    "2026-12-12T10:15:00Z",
    "2026-12-12T10:15:00",              # naive: read as UTC
    "2026-12-12T11:15:00+01:00",
])
def test_readable_stamps_name_the_same_instant(raw):
    stamp = parse_stamp(raw)
    assert stamp == INSTANT
    assert stamp.utcoffset() is not None


def test_a_naive_stamp_is_utc_not_local(monkeypatch):
    import time

    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    try:
        assert parse_stamp("2026-12-12T10:15:00").utcoffset() == timedelta(0)
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("raw", [
    "not a date", "", None, 1765535400, {"at": "x"},
    "0001-01-01T00:00:00+01:00", "9999-12-31T23:59:59-01:00",  # no such time in UTC
])
def test_unreadable_stamps_are_none(raw):
    assert parse_stamp(raw) is None


def test_undated_sorts_before_every_real_stamp():
    assert UNDATED.tzinfo is timezone.utc
    assert UNDATED < parse_stamp("0001-01-01T00:00:01+00:00")


def test_stamps_names_are_exported():
    import nthlayer_bench.sre.stamps as stamps

    assert {"UNDATED", "parse_stamp"} <= set(stamps.__all__)
