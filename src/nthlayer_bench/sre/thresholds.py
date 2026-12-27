"""Judgment-threshold readouts shared by the situation board and escalation.

Two shapes come from nthlayer-workers' measure module (opensrm-g32d):

- the ``judgment_threshold_evaluation`` assessment, whose
  ``data.outcome`` is nthlayer-common's ``ThresholdOutcome.to_dict()``.
  It is parsed here with ``ThresholdOutcome.from_dict``, the one
  canonical reader, never re-implemented;
- the threshold ``quality_breach`` verdict, whose
  ``metadata.custom.breaching_bounds`` lists each breaching row as
  ``{"bound", "measured", "limit"}``, plus ``"segment"`` for a segments
  threshold (workers ``measure/thresholds/phase.py::breach_readout``).

The helpers that make any text from core safe to show live here too:
``one_line``, ``plain_text``, ``short_reason``, ``describe_exception`` and
``safe_dict``, used across the bench.

Pure: no I/O and no Textual. Spec: OPENSRM-CORE-v2 §5.5.6 (E3: a bound
that cannot be measured MUST be reported as not evaluable, never shown as
within bounds; E4: breach > not evaluable > within). Bead: opensrm-56ks.

An evaluation older than ``STALE_AFTER_SECONDS`` is marked stale and ranked
with not_evaluable: measure has stopped re-emitting it (measure down, the
threshold removed, the service retired), so its status is not present
health [opensrm-gu9p].
"""
from __future__ import annotations

import enum
import numbers
import unicodedata
from dataclasses import dataclass
from datetime import datetime

from nthlayer_common.manifest import BoundResult, SegmentResult, ThresholdOutcome

from nthlayer_bench.sre.stamps import UNDATED, parse_stamp

ASSESSMENT_KIND = "judgment_threshold_evaluation"

# Display order on the board: what needs a look first. An unreadable row
# ranks with not_evaluable: in both cases the bench cannot say the
# threshold is within bounds.
UNREADABLE = "unreadable"
_STATUS_RANK = {"breach": 0, "not_evaluable": 1, UNREADABLE: 1, "within": 2}
_NOT_EVALUABLE_RANK = _STATUS_RANK["not_evaluable"]

# measure re-emits every threshold's evaluation at least once per heartbeat
# (workers measure/thresholds/phase.py: DEFAULT_THRESHOLD_HEARTBEAT_SECONDS
# 3600, checked each run of DEFAULT_THRESHOLD_INTERVAL_SECONDS 900, each run
# bounded by THRESHOLD_PHASE_TIMEOUT_SECONDS 120), so at the workers
# defaults a live threshold's newest evaluation is at most about 4,620s
# old. Twice the heartbeat leaves room for that. Bench cannot read the
# heartbeat a deployment configured (MEASURE_THRESHOLD_HEARTBEAT): with a
# longer one, pass a matching stale_after.
WORKERS_DEFAULT_HEARTBEAT_SECONDS = 3600.0
STALE_AFTER_SECONDS = 2 * WORKERS_DEFAULT_HEARTBEAT_SECONDS


class StaleReason(enum.Enum):
    """Why an evaluation cannot be shown as current
    (``ThresholdEvaluation.stale_reason``; see :func:`stale_reason_for`)."""

    OLD = "old"
    STAMPED_AHEAD = "stamped_ahead"
    UNDATED = "undated"


@dataclass
class ThresholdEvaluation:
    """The newest evaluation of one threshold of one service.

    ``outcome`` is None when the newest assessment's outcome could not be
    parsed; the row is still shown (as ``unreadable``) rather than dropped
    or replaced by an older evaluation, which would show a stale status as
    if it were current.

    ``stale_reason`` says why the evaluation cannot be shown as current
    (see :func:`stale_reason_for`), or is None when it can; ``stale`` and
    ``stamped_ahead`` are read from it, so they cannot disagree.
    ``status`` stays what measure last reported."""

    service: str
    threshold_key: str
    evaluated_at: str
    assessment_id: str
    outcome: ThresholdOutcome | None
    stale_reason: StaleReason | None = None

    @property
    def stale(self) -> bool:
        return self.stale_reason is not None

    @property
    def stamped_ahead(self) -> bool:
        """Stale because its stamp is further ahead of now than the cutoff
        (clock skew), not because it is old."""
        return self.stale_reason is StaleReason.STAMPED_AHEAD

    @property
    def status(self) -> str:
        return self.outcome.status if self.outcome is not None else UNREADABLE


@dataclass
class BreachingBound:
    """One row of a threshold breach verdict's ``breaching_bounds``.

    ``measured`` and ``limit`` are kept as sent: ``limit`` is a ratio or a
    Duration string, and for a Duration bound ``measured`` is seconds."""

    bound: object
    measured: object
    limit: object
    segment: object | None = None


# ------------------------------------------------------------------ #
# Parsing                                                              #
# ------------------------------------------------------------------ #

def latest_evaluations(
    rows: list[object],
    *,
    now: datetime,
    stale_after: float = STALE_AFTER_SECONDS,
) -> list[ThresholdEvaluation]:
    """The newest ``judgment_threshold_evaluation`` per (service,
    threshold_key), ordered for display (see :func:`display_order`).

    A row that is not a dict, or has no string ``service`` or
    ``data.threshold_key``, cannot be attributed to a threshold and is
    skipped. Each is marked stale against ``now`` (timezone-aware) by
    :func:`stale_reason_for`; ``stale_after`` must be at least 0 and not
    NaN, or ValueError is raised.

    Newest is by the parsed ``created_at`` instant, then ``id``, so stamps
    written with different UTC offsets compare as times, not text. A row
    whose stamp is further ahead of ``now`` than ``stale_after`` (clock
    skew) wins only when no row with a believable stamp exists, and a row
    whose stamp cannot be read only when neither does: neither may hide a
    fresh evaluation [opensrm-69zv]."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    _check_stale_after(stale_after)
    newest: dict[tuple[str, str], dict] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        service = row.get("service")
        data = row.get("data")
        key = data.get("threshold_key") if isinstance(data, dict) else None
        if not isinstance(service, str) or not isinstance(key, str):
            continue
        current = newest.get((service, key))
        if current is None or _recency(row, now, stale_after) > _recency(
            current, now, stale_after
        ):
            newest[(service, key)] = row
    evaluations = [
        ThresholdEvaluation(
            service=service,
            threshold_key=key,
            evaluated_at=_str(row.get("created_at")),
            assessment_id=_str(row.get("id")),
            outcome=_parse_outcome(row["data"].get("outcome")),
            stale_reason=stale_reason_for(
                row.get("created_at"), now=now, stale_after=stale_after
            ),
        )
        for (service, key), row in newest.items()
    ]
    return sorted(evaluations, key=display_order)


def stale_reason_for(
    created_at: object, *, now: datetime, stale_after: float
) -> StaleReason | None:
    """Why an evaluation stamped ``created_at`` cannot be shown as current,
    or None when it can:

    - ``UNDATED``: not an ISO 8601 string, so its age is unknown;
    - ``OLD``: more than ``stale_after`` seconds before ``now``;
    - ``STAMPED_AHEAD``: more than ``stale_after`` seconds after
      ``now``. Up to that far ahead is clock skew and current; further
      ahead it is stale, so a skewed stamp cannot hold a row current
      forever [opensrm-gvtr].

    A naive stamp is read as UTC (workers writes an aware one).
    ``stale_after`` must be at least 0: below it a stamp could be both too
    old and too far ahead, and NaN would make every stamp current."""
    _check_stale_after(stale_after)
    return _reason_for(parse_stamp(created_at), now, stale_after)


def _check_stale_after(stale_after: float) -> None:
    if not stale_after >= 0:  # also refuses NaN
        raise ValueError(f"stale_after must be at least 0, got {stale_after!r}")


def _reason_for(
    stamp: datetime | None, now: datetime, stale_after: float
) -> StaleReason | None:
    """:func:`stale_reason_for` for a stamp already parsed."""
    if stamp is None:
        return StaleReason.UNDATED
    age = (now - stamp).total_seconds()
    if age > stale_after:
        return StaleReason.OLD
    if -age > stale_after:
        return StaleReason.STAMPED_AHEAD
    return None


def display_order(evaluation: ThresholdEvaluation) -> tuple[int, str, str]:
    """Breach first, then not evaluable, unreadable or stale, then within
    (E4); then by service and threshold key. A stale evaluation ranks with
    not_evaluable whatever it last reported."""
    rank = _STATUS_RANK.get(evaluation.status, _NOT_EVALUABLE_RANK)
    return (
        _NOT_EVALUABLE_RANK if evaluation.stale else rank,
        evaluation.service,
        evaluation.threshold_key,
    )


def parse_breaching_bounds(custom: dict) -> list[BreachingBound]:
    """``metadata.custom.breaching_bounds`` of a breach verdict. Empty for
    a verdict without them (an SLO breach) or with a non-list value; a
    non-dict entry is skipped."""
    raw = custom.get("breaching_bounds")
    if not isinstance(raw, list):
        return []
    return [
        BreachingBound(
            bound=row.get("bound"),
            measured=row.get("measured"),
            limit=row.get("limit"),
            segment=row.get("segment"),
        )
        for row in raw
        if isinstance(row, dict)
    ]


def _parse_outcome(raw: object) -> ThresholdOutcome | None:
    try:
        return ThresholdOutcome.from_dict(raw)  # type: ignore[arg-type]
    except (ValueError, TypeError):
        # from_dict raises ValueError for a malformed payload, and an
        # iteration over a non-iterable bounds/segments raises TypeError.
        return None


# Which row of a threshold is "newest": a stamp in the past or near now
# (however old: age is not the test here, skew is) beats one stamped too
# far ahead, and either beats one that cannot be read; then by instant,
# then by id.
_UNDATED_TIER, _STAMPED_AHEAD_TIER, _PAST_OR_NEAR_TIER = 0, 1, 2
_TIER = {
    StaleReason.UNDATED: _UNDATED_TIER,
    StaleReason.STAMPED_AHEAD: _STAMPED_AHEAD_TIER,
    StaleReason.OLD: _PAST_OR_NEAR_TIER,
    None: _PAST_OR_NEAR_TIER,
}


def _recency(row: dict, now: datetime, stale_after: float) -> tuple[int, datetime, str]:
    stamp = parse_stamp(row.get("created_at"))
    tier = _TIER[_reason_for(stamp, now, stale_after)]
    # UNDATED here is stamps' sort sentinel (the earliest instant), not
    # StaleReason.UNDATED: it orders unreadable stamps within their tier.
    return (tier, stamp or UNDATED, _str(row.get("id")))


def _str(value: object) -> str:
    return value if isinstance(value, str) else ""


# ------------------------------------------------------------------ #
# Formatting                                                           #
# ------------------------------------------------------------------ #

def safe_dict(value: object) -> dict:
    """``value`` if it is a dict, else ``{}``. Core stores most of a verdict as
    sent, and one malformed row must not hide the others [opensrm-ga2a]."""
    return value if isinstance(value, dict) else {}


def one_line(value: object) -> str:
    """``value`` as display text on a single line: a str as is, anything
    else via ``repr``, with control characters escaped and a tab or
    any Unicode space shown as a plain one. Threshold keys and
    segment names are author-chosen, and a newline in one must not forge
    a row of its own."""
    text = value if isinstance(value, str) else repr(value)
    return "".join(_shown(ch) for ch in text)


def _shown(ch: str) -> str:
    if ch.isprintable():
        return ch
    if ch == "\t" or unicodedata.category(ch) == "Zs":
        return " "
    return ch.encode("unicode_escape").decode("ascii")


def plain_text(text: str) -> str:
    """``text`` with control characters escaped as :func:`one_line` does, but
    its line breaks kept: for text that has a widget or toast to itself."""
    return "\n".join(one_line(line) for line in text.replace("\r\n", "\n").split("\n"))


def short_reason(text: str) -> str:
    """``text`` on one line, short enough to follow another message."""
    return one_line(text)[:200]


def describe_exception(exc: BaseException) -> str:
    """What an unexpected exception was, as a :func:`short_reason`."""
    return short_reason(f"{type(exc).__name__}: {exc}")


def format_value(value: object, *, seconds: bool = False) -> str:
    """A measured value or limit. A number prints with 12 significant
    digits, the precision the workers' breach summary uses, so a value
    just over its limit does not print as the limit; ``seconds`` adds the
    unit for a Duration bound's measurement. None is ``n/a``."""
    if value is None:
        return "n/a"
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        try:
            return f"{float(value):.12g}" + ("s" if seconds else "")
        except OverflowError:
            # An int beyond float range (only a malformed row carries one)
            # prints as itself rather than breaking the whole board.
            pass
    return one_line(value)


def describe_bound(bound: BoundResult) -> str:
    """One bound of an evaluation: status, measured value, limit, reason."""
    duration = isinstance(bound.limit, str)
    text = (
        f"{one_line(bound.bound)}: {bound.status}, "
        f"measured {format_value(bound.measured, seconds=duration)}, "
        f"limit {format_value(bound.limit)}"
    )
    if bound.reason is not None:
        text += f" ({one_line(bound.reason)})"
    return text


def describe_segment(segment: SegmentResult) -> str:
    """One listed segment of a segments evaluation. ``measured`` is the
    segment's variance from the overall rate."""
    text = (
        f"segment {one_line(segment.segment)}: {segment.status}, "
        f"variance {format_value(segment.measured)}"
    )
    if segment.reason is not None:
        text += f" ({one_line(segment.reason)})"
    return text


def describe_breaching_bound(row: BreachingBound) -> str:
    """One row of a breach verdict's breaching_bounds."""
    name = one_line(row.bound)
    if row.segment is not None:
        name += f" (segment {one_line(row.segment)})"
    duration = isinstance(row.limit, str)
    return (
        f"{name}: measured {format_value(row.measured, seconds=duration)}, "
        f"limit {format_value(row.limit)}"
    )


def evaluation_detail_lines(evaluation: ThresholdEvaluation) -> list[str]:
    """The detail under an evaluation's headline: every bound and segment
    that is not within bounds. A within-bounds threshold has none."""
    if evaluation.outcome is None:
        return ["outcome could not be read"]
    lines = [describe_bound(b) for b in evaluation.outcome.bounds if b.status != "within"]
    lines += [describe_segment(s) for s in evaluation.outcome.segments if s.status != "within"]
    return lines


__all__ = [
    "ASSESSMENT_KIND",
    "STALE_AFTER_SECONDS",
    "UNREADABLE",
    "WORKERS_DEFAULT_HEARTBEAT_SECONDS",
    "BreachingBound",
    "StaleReason",
    "ThresholdEvaluation",
    "describe_bound",
    "describe_breaching_bound",
    "describe_segment",
    "display_order",
    "evaluation_detail_lines",
    "format_value",
    "latest_evaluations",
    "one_line",
    "parse_breaching_bounds",
    "stale_reason_for",
]
