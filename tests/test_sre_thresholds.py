"""Tests for ``nthlayer_bench.sre.thresholds`` (opensrm-56ks).

Fixtures come from the producers (see ``threshold_fixtures``); the
statuses and reasons they carry are those of OPENSRM-CORE-v2 §5.5.6.
"""
from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pytest

from nthlayer_common.manifest import ThresholdOutcome
from threshold_fixtures import SERVICE, breach_verdict, case, evaluation_assessment

from nthlayer_bench.sre.thresholds import (
    StaleReason,
    stale_reason_for,
    STALE_AFTER_SECONDS,
    ThresholdEvaluation,
    UNREADABLE,
    BreachingBound,
    describe_bound,
    describe_breaching_bound,
    describe_exception,
    describe_segment,
    evaluation_detail_lines,
    format_value,
    latest_evaluations,
    one_line,
    parse_breaching_bounds,
    plain_text,
)

# Within STALE_AFTER_SECONDS of the fixtures' created_at (10:00 and 09:00),
# so only the staleness tests see a stale row.
NOW = datetime(2026, 12, 12, 10, 30, tzinfo=UTC)

ALL_CASES = [
    "segments_breach",
    "feedback_latency_breach",
    "audit_backlog_lower_bound",
    "calibration_not_evaluable",
    "stability_within",
]


def test_fixture_list_covers_every_status():
    """Guards the corpus itself: each spec status is exercised."""
    statuses = {case(name)["outcome"]["status"] for name in ALL_CASES}
    assert statuses == {"breach", "not_evaluable", "within"}


# ------------------------------------------------------------------ #
# latest_evaluations                                                   #
# ------------------------------------------------------------------ #

def test_one_evaluation_per_threshold_with_parsed_outcome():
    rows = [evaluation_assessment(name) for name in ALL_CASES]
    evaluations = latest_evaluations(rows, now=NOW)
    assert len(evaluations) == len(ALL_CASES)
    for evaluation in evaluations:
        assert evaluation.service == SERVICE
        assert isinstance(evaluation.outcome, ThresholdOutcome)
    by_key = {e.threshold_key: e for e in evaluations}
    for name in ALL_CASES:
        c = case(name)
        assert by_key[c["threshold_key"]].outcome == ThresholdOutcome.from_dict(c["outcome"])


def test_newest_row_per_threshold_wins_regardless_of_input_order():
    older = evaluation_assessment("stability_within", assessment_id="a-old",
                                  created_at="2026-12-12T09:00:00+00:00")
    newer = evaluation_assessment("stability_within", assessment_id="a-new",
                                  created_at="2026-12-12T10:00:00+00:00")
    newer["data"]["outcome"]["status"] = "not_evaluable"
    for rows in ([older, newer], [newer, older]):
        (evaluation,) = latest_evaluations(rows, now=NOW)
        assert evaluation.assessment_id == "a-new"
        assert evaluation.status == "not_evaluable"


def test_same_created_at_tiebreaks_on_id():
    a = evaluation_assessment("stability_within", assessment_id="a-1")
    b = evaluation_assessment("stability_within", assessment_id="a-2")
    for rows in ([a, b], [b, a]):
        (evaluation,) = latest_evaluations(rows, now=NOW)
        assert evaluation.assessment_id == "a-2"


def test_same_key_on_two_services_kept_apart():
    a = evaluation_assessment("stability_within", service="svc-a")
    b = evaluation_assessment("stability_within", service="svc-b")
    assert [e.service for e in latest_evaluations([a, b], now=NOW)] == ["svc-a", "svc-b"]


def test_display_order_breach_then_not_evaluable_then_within():
    rows = [evaluation_assessment(name) for name in reversed(ALL_CASES)]
    statuses = [e.status for e in latest_evaluations(rows, now=NOW)]
    assert statuses == ["breach", "breach", "breach", "not_evaluable", "within"]


def test_not_evaluable_is_listed_with_its_reason():
    """E3: not evaluable is reported, never dropped or shown as within."""
    (evaluation,) = latest_evaluations([evaluation_assessment("calibration_not_evaluable")], now=NOW)
    assert evaluation.status == "not_evaluable"
    assert evaluation.outcome is not None
    assert [b.reason for b in evaluation.outcome.bounds] == ["no_data_source"]
    assert len(evaluation_detail_lines(evaluation)) == 1


def test_unknown_reason_from_a_newer_writer_is_kept():
    row = evaluation_assessment("calibration_not_evaluable")
    row["data"]["outcome"]["bounds"][0]["reason"] = "probe_offline"
    (evaluation,) = latest_evaluations([row], now=NOW)
    assert evaluation.outcome is not None
    assert evaluation.outcome.bounds[0].reason == "probe_offline"


def test_newest_unreadable_row_is_shown_not_replaced_by_an_older_one():
    older = evaluation_assessment("stability_within", assessment_id="a-old",
                                  created_at="2026-12-12T09:00:00+00:00")
    newer = evaluation_assessment("stability_within", assessment_id="a-new",
                                  created_at="2026-12-12T10:00:00+00:00")
    newer["data"]["outcome"]["status"] = "green"  # not a spec status
    (evaluation,) = latest_evaluations([older, newer], now=NOW)
    assert evaluation.assessment_id == "a-new"
    assert evaluation.outcome is None
    assert evaluation.status == UNREADABLE
    assert len(evaluation_detail_lines(evaluation)) == 1


def test_malformed_outcomes_are_unreadable_not_errors():
    for outcome in (None, "breach", [], {"type": "stability"},
                    {"type": "stability", "status": "within", "bounds": 5},
                    {"type": "stability", "status": "within", "bounds": ["x"]}):
        row = evaluation_assessment("stability_within")
        row["data"]["outcome"] = outcome
        (evaluation,) = latest_evaluations([row], now=NOW)
        assert evaluation.status == UNREADABLE, outcome


def test_rows_without_a_threshold_identity_are_skipped():
    good = evaluation_assessment("stability_within")
    no_service = evaluation_assessment("stability_within")
    del no_service["service"]
    no_key = evaluation_assessment("stability_within")
    del no_key["data"]["threshold_key"]
    bad_data = evaluation_assessment("stability_within")
    bad_data["data"] = "x"
    rows = ["not-a-dict", None, no_service, no_key, bad_data, good]
    assert [e.assessment_id for e in latest_evaluations(rows, now=NOW)] == [good["id"]]


def test_empty_input():
    assert latest_evaluations([], now=NOW) == []


# ------------------------------------------------------------------ #
# detail lines                                                         #
# ------------------------------------------------------------------ #

def test_detail_lines_cover_every_bound_and_segment_not_within():
    """segments_breach: the breaching bound, plus smb (breach) and
    consumer (not evaluable); enterprise is within and omitted."""
    (evaluation,) = latest_evaluations([evaluation_assessment("segments_breach")], now=NOW)
    assert len(evaluation_detail_lines(evaluation)) == 3


def test_within_threshold_has_no_detail_lines():
    (evaluation,) = latest_evaluations([evaluation_assessment("stability_within")], now=NOW)
    assert evaluation_detail_lines(evaluation) == []


# ------------------------------------------------------------------ #
# breaching_bounds                                                     #
# ------------------------------------------------------------------ #

def test_breaching_bounds_parsed_from_breach_verdict():
    for name in ("segments_breach", "feedback_latency_breach", "audit_backlog_lower_bound"):
        custom = breach_verdict(name)["metadata"]["custom"]
        expected = [
            BreachingBound(bound=r["bound"], measured=r["measured"], limit=r["limit"],
                           segment=r.get("segment"))
            for r in case(name)["breaching_bounds"]
        ]
        assert parse_breaching_bounds(custom) == expected


def test_segments_breach_row_carries_its_segment():
    custom = breach_verdict("segments_breach")["metadata"]["custom"]
    (row,) = parse_breaching_bounds(custom)
    assert row.segment == "smb"


def test_no_breaching_bounds_for_slo_breach_or_bad_values():
    assert parse_breaching_bounds({"severity": "high"}) == []
    assert parse_breaching_bounds({"breaching_bounds": None}) == []
    assert parse_breaching_bounds({"breaching_bounds": "maximum_age"}) == []
    assert parse_breaching_bounds({"breaching_bounds": {"bound": "b"}}) == []
    assert parse_breaching_bounds({"breaching_bounds": 5}) == []  # not iterable
    assert parse_breaching_bounds({"breaching_bounds": ["x", 3, {"bound": "b"}]}) == [
        BreachingBound(bound="b", measured=None, limit=None, segment=None)
    ]


# ------------------------------------------------------------------ #
# formatting helpers                                                   #
# ------------------------------------------------------------------ #

def test_one_line_escapes_control_characters_only():
    text = one_line("tier\nsmb\x1b[31m é")
    assert "\n" not in text and "\x1b" not in text
    assert "é" in text


def test_format_value_keeps_a_value_just_over_its_limit_distinct():
    assert format_value(0.0500000001) != format_value(0.05)


def test_format_value_does_not_treat_bool_as_number():
    assert format_value(True) == one_line(True)
    assert format_value(None) != format_value(0)


def test_huge_integer_measurement_renders_instead_of_raising():
    """A JSON int beyond float range must not break the board."""
    row = evaluation_assessment("calibration_not_evaluable")
    row["data"]["outcome"]["bounds"][0]["measured"] = 10**400
    (evaluation,) = latest_evaluations([row], now=NOW)
    assert len(evaluation_detail_lines(evaluation)) == 1
    assert format_value(10**400) == str(10**400)


# ------------------------------------------------------------------ #
# What the rows say                                                    #
# ------------------------------------------------------------------ #
# These functions' return value IS their contract (the bead requires the
# segment, reason, measured value, limit and unit to be shown), so they
# are asserted exactly. Expected values are the producer fixtures' own
# numbers: see fixtures/threshold_producer_outputs.json.

def _outcome(name: str) -> ThresholdOutcome:
    return ThresholdOutcome.from_dict(case(name)["outcome"])


def test_breaching_row_shows_segment_measured_and_limit():
    (row,) = parse_breaching_bounds(breach_verdict("segments_breach")["metadata"]["custom"])
    assert describe_breaching_bound(row) == (
        "maximum_variance_from_overall (segment smb): measured 0.08, limit 0.05"
    )


def test_breaching_duration_row_measures_in_seconds():
    (row,) = parse_breaching_bounds(
        breach_verdict("feedback_latency_breach")["metadata"]["custom"]
    )
    assert describe_breaching_bound(row) == "maximum_p90: measured 90000s, limit 24h"


def test_bound_rows_show_status_measured_limit_and_reason():
    (calibration,) = _outcome("calibration_not_evaluable").bounds
    assert describe_bound(calibration) == (
        "maximum_brier_score: not_evaluable, measured n/a, limit 0.05 (no_data_source)"
    )
    (backlog,) = _outcome("audit_backlog_lower_bound").bounds
    assert describe_bound(backlog) == (
        "maximum_age: breach, measured 172800s, limit 24h (lower_bound)"
    )
    p50, p90 = _outcome("feedback_latency_breach").bounds
    assert describe_bound(p90) == "maximum_p90: breach, measured 90000s, limit 24h"


def test_segment_rows_show_name_status_variance_and_reason():
    segments = {s.segment: s for s in _outcome("segments_breach").segments}
    assert describe_segment(segments["smb"]) == "segment smb: breach, variance 0.08"
    assert describe_segment(segments["consumer"]) == (
        "segment consumer: not_evaluable, variance n/a (no_data)"
    )


# ------------------------------------------------------------------ #
# Staleness (opensrm-gu9p)                                             #
# ------------------------------------------------------------------ #
# measure stamps created_at with datetime.now(UTC).isoformat() (workers
# measure/thresholds/phase.py), an aware "+00:00" stamp; the naive, "Z" and
# unreadable stamps below are defensive.

def _aged(name: str, created_at: object, **kwargs) -> ThresholdEvaluation:
    row = evaluation_assessment(name)
    row["created_at"] = created_at
    (evaluation,) = latest_evaluations([row], now=NOW, **kwargs)
    return evaluation


def test_the_cutoff_is_twice_the_workers_default_heartbeat():
    assert STALE_AFTER_SECONDS == 2 * 3600


@pytest.mark.parametrize(("age", "stale"), [
    (0, False),
    (STALE_AFTER_SECONDS, False),       # at the cutoff: still current
    (STALE_AFTER_SECONDS + 1, True),
    (-60, False),                       # small clock skew: still current
    (-STALE_AFTER_SECONDS, False),      # skew up to the cutoff: current
    (-(STALE_AFTER_SECONDS + 1), True),  # further ahead: stale [opensrm-gvtr]
])
def test_stale_past_the_cutoff(age, stale):
    stamp = (NOW - timedelta(seconds=age)).isoformat()
    evaluation = _aged("stability_within", stamp)
    assert (evaluation.stale, evaluation.status) == (stale, "within")


@pytest.fixture
def non_utc_local_zone(monkeypatch):
    """Runs a test with the host's local zone set away from UTC, so reading
    a naive stamp as local time instead of UTC would show."""
    monkeypatch.setenv("TZ", "America/New_York")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize(("age", "stale"), [
    (STALE_AFTER_SECONDS, False),
    (STALE_AFTER_SECONDS + 1, True),
])
def test_a_naive_stamp_is_read_as_utc(non_utc_local_zone, age, stale):
    naive = (NOW - timedelta(seconds=age)).replace(tzinfo=None).isoformat()
    assert _aged("stability_within", naive).stale is stale


def test_stale_after_overrides_the_cutoff():
    stamp = (NOW - timedelta(seconds=120)).isoformat()
    assert _aged("stability_within", stamp, stale_after=60).stale is True
    assert _aged("stability_within", stamp, stale_after=180).stale is False


@pytest.mark.parametrize(("stamp", "stale"), [
    ("2026-12-12T10:29:00Z", False),
    ("2026-12-12T10:29:00", False),     # naive: read as UTC
    ("2026-12-12T07:00:00", True),
    ("not a date", True),               # unreadable: its age is unknown
    ("", True),
    (None, True),
    (1765535400, True),
])
def test_stamp_shapes(stamp, stale):
    assert _aged("stability_within", stamp).stale is stale


def test_now_must_be_aware():
    with pytest.raises(ValueError):
        latest_evaluations([evaluation_assessment("stability_within")],
                           now=NOW.replace(tzinfo=None))


def test_a_stale_row_ranks_with_not_evaluable_and_keeps_its_status():
    old = (NOW - timedelta(seconds=STALE_AFTER_SECONDS + 1)).isoformat()
    fresh = NOW.isoformat()
    rows = [
        {**evaluation_assessment("segments_breach", service="a-stale"), "created_at": old},
        {**evaluation_assessment("segments_breach", service="b-fresh"), "created_at": fresh},
        {**evaluation_assessment("calibration_not_evaluable", service="c"), "created_at": fresh},
        {**evaluation_assessment("stability_within", service="d-stale"), "created_at": old},
        {**evaluation_assessment("stability_within", service="e-fresh"), "created_at": fresh},
    ]
    order = [(e.service, e.status, e.stale) for e in latest_evaluations(rows, now=NOW)]
    assert order == [
        ("b-fresh", "breach", False),
        ("a-stale", "breach", True),
        ("c", "not_evaluable", False),
        ("d-stale", "within", True),
        ("e-fresh", "within", False),
    ]


def test_staleness_names_are_exported():
    import nthlayer_bench.sre.thresholds as thresholds

    assert {
        "STALE_AFTER_SECONDS", "WORKERS_DEFAULT_HEARTBEAT_SECONDS",
        "StaleReason", "stale_reason_for",
    } <= set(thresholds.__all__)
    assert not {"is_stale", "stale_reason"} & set(thresholds.__all__)


def test_the_sre_package_exports_the_stale_reason_type():
    # ThresholdEvaluation is exported from the package, so the type of its
    # stale_reason field is too [opensrm-ucbm].
    import nthlayer_bench.sre as sre
    import nthlayer_bench.sre.thresholds as thresholds

    assert "StaleReason" in sre.__all__
    assert sre.StaleReason is thresholds.StaleReason


def test_all_is_sorted_within_its_groups():
    # Constants, then classes, then functions, each sorted [opensrm-5bha].
    import nthlayer_bench.sre.thresholds as thresholds

    names = thresholds.__all__
    groups = (
        [n for n in names if n.isupper()],
        [n for n in names if n[0].isupper() and not n.isupper()],
        [n for n in names if n[0].islower()],
    )
    assert [n for group in groups for n in group] == names
    assert all(group == sorted(group) for group in groups)


# ------------------------------------------------------------------ #
# One stale reason (opensrm-1cg0)                                      #
# ------------------------------------------------------------------ #

@pytest.mark.parametrize(("offset", "reason"), [
    (0, None),
    (-STALE_AFTER_SECONDS, None),
    (-(STALE_AFTER_SECONDS + 1), StaleReason.OLD),
    (STALE_AFTER_SECONDS, None),
    (STALE_AFTER_SECONDS + 1, StaleReason.STAMPED_AHEAD),
])
def test_stale_reason_at_the_cutoff(offset, reason):
    stamp = (NOW + timedelta(seconds=offset)).isoformat()
    assert stale_reason_for(stamp, now=NOW, stale_after=STALE_AFTER_SECONDS) is reason


@pytest.mark.parametrize("stamp", ["not a date", "", None, 1765535400])
def test_an_unreadable_stamp_is_undated(stamp):
    assert stale_reason_for(stamp, now=NOW, stale_after=STALE_AFTER_SECONDS) is StaleReason.UNDATED


# A cutoff below 0 would let one stamp be both too old and too far ahead;
# NaN would make every stamp current [opensrm-5bha].
@pytest.mark.parametrize("stale_after", [-1, -STALE_AFTER_SECONDS, float("nan")])
def test_a_negative_or_nan_cutoff_is_refused(stale_after):
    stamp = NOW.isoformat()
    with pytest.raises(ValueError, match="stale_after"):
        stale_reason_for(stamp, now=NOW, stale_after=stale_after)
    with pytest.raises(ValueError, match="stale_after"):
        latest_evaluations([], now=NOW, stale_after=stale_after)


@pytest.mark.parametrize(("stale_after", "offset", "reason"), [
    (0, 0, None),                          # the cutoff is inclusive
    (0, 1, StaleReason.STAMPED_AHEAD),
    (0, -1, StaleReason.OLD),
    (float("inf"), -10**9, None),          # nothing is stale by age or skew
    (float("inf"), 10**9, None),
])
def test_cutoffs_at_the_edge_of_the_range(stale_after, offset, reason):
    stamp = (NOW + timedelta(seconds=offset)).isoformat()
    assert stale_reason_for(stamp, now=NOW, stale_after=stale_after) is reason


@pytest.mark.parametrize(("offset", "reason", "stale", "ahead"), [
    (0, None, False, False),
    (-(STALE_AFTER_SECONDS + 1), StaleReason.OLD, True, False),
    (STALE_AFTER_SECONDS + 1, StaleReason.STAMPED_AHEAD, True, True),
])
def test_the_flags_are_read_from_the_one_reason(offset, reason, stale, ahead):
    evaluation = _aged("stability_within", (NOW + timedelta(seconds=offset)).isoformat())
    assert (evaluation.stale_reason, evaluation.stale, evaluation.stamped_ahead) == (
        reason, stale, ahead,
    )


def test_an_undated_evaluation_is_stale_not_stamped_ahead():
    evaluation = _aged("stability_within", "not a date")
    assert (evaluation.stale_reason, evaluation.stale, evaluation.stamped_ahead) == (
        StaleReason.UNDATED, True, False,
    )


# ------------------------------------------------------------------ #
# Which row is newest (opensrm-69zv)                                   #
# ------------------------------------------------------------------ #
# Stamps are built as workers writes them (datetime.now(UTC).isoformat(),
# measure/thresholds/phase.py); the skewed, offset and unreadable ones are
# the defensive shapes.

def _row(stamp: object, assessment_id: str) -> dict:
    row = evaluation_assessment("stability_within", assessment_id=assessment_id)
    row["created_at"] = stamp
    return row


def _ahead(seconds: float) -> str:
    return (NOW + timedelta(seconds=seconds)).isoformat()


def _newest(rows: list[dict]) -> ThresholdEvaluation:
    (evaluation,) = latest_evaluations(rows, now=NOW)
    return evaluation


def test_a_skewed_row_does_not_hide_a_fresh_one():
    fresh = _row(_ahead(-60), "jte-fresh")
    skewed = _row("2099-01-01T00:00:00+00:00", "jte-skewed")
    for rows in ([fresh, skewed], [skewed, fresh]):
        evaluation = _newest(rows)
        assert (evaluation.assessment_id, evaluation.stale, evaluation.stamped_ahead) == (
            "jte-fresh", False, False,
        )


def test_a_skewed_row_alone_is_shown_stale_and_stamped_ahead():
    evaluation = _newest([_row(_ahead(STALE_AFTER_SECONDS + 1), "jte-skewed")])
    assert (evaluation.stale, evaluation.stamped_ahead, evaluation.status) == (
        True, True, "within",
    )


def test_a_row_ahead_within_the_cutoff_still_counts_as_newest():
    older = _row(_ahead(-60), "jte-older")
    ahead = _row(_ahead(STALE_AFTER_SECONDS), "jte-ahead")
    evaluation = _newest([ahead, older])
    assert (evaluation.assessment_id, evaluation.stale, evaluation.stamped_ahead) == (
        "jte-ahead", False, False,
    )


def test_an_old_stale_row_is_not_stamped_ahead():
    evaluation = _newest([_row(_ahead(-(STALE_AFTER_SECONDS + 1)), "jte-old")])
    assert (evaluation.stale, evaluation.stamped_ahead) == (True, False)


def test_an_old_row_beats_a_skewed_one():
    # The tiers test skew, not age: a row far in the past still beats one
    # stamped too far ahead, and shows stale as old [opensrm-1cg0].
    old = _row(_ahead(-3 * STALE_AFTER_SECONDS), "jte-z-old")
    skewed = _row("2099-01-01T00:00:00+00:00", "jte-a-skewed")
    for rows in ([old, skewed], [skewed, old]):
        evaluation = _newest(rows)
        assert (evaluation.assessment_id, evaluation.stale_reason) == ("jte-z-old", StaleReason.OLD)


def test_an_unreadable_stamp_does_not_hide_a_readable_one():
    old = _row(_ahead(-(STALE_AFTER_SECONDS + 1)), "jte-old")
    for unreadable in ("not a date", "", None, 1765535400):
        evaluation = _newest([_row(unreadable, "jte-unreadable"), old])
        assert evaluation.assessment_id == "jte-old"


@pytest.mark.parametrize("unreadable", ["not a date", "", None, 1765535400])
def test_a_skewed_stamp_beats_an_unreadable_one(unreadable):
    skewed = _row(_ahead(STALE_AFTER_SECONDS + 1), "jte-a-skewed")
    for rows in ([_row(unreadable, "jte-z-unreadable"), skewed],
                 [skewed, _row(unreadable, "jte-z-unreadable")]):
        evaluation = _newest(rows)
        assert (evaluation.assessment_id, evaluation.stamped_ahead) == ("jte-a-skewed", True)


def test_one_instant_in_two_spellings_tiebreaks_on_id():
    # Z and +00:00 name the same instant: the id decides, not the spelling.
    z = _row("2026-12-12T10:15:00Z", "jte-a")
    utc = _row("2026-12-12T10:15:00+00:00", "jte-b")
    assert _newest([z, utc]).assessment_id == "jte-b"
    assert _newest([utc, z]).assessment_id == "jte-b"


def test_newest_compares_instants_not_text():
    # 09:45-01:00 is 10:45 UTC, later than 10:15+00:00 though it sorts first as text.
    utc = _row("2026-12-12T10:15:00+00:00", "jte-utc")
    offset = _row("2026-12-12T09:45:00-01:00", "jte-offset")
    assert _newest([utc, offset]).assessment_id == "jte-offset"
    assert _newest([offset, utc]).assessment_id == "jte-offset"


@pytest.mark.parametrize(("text", "shown"), [
    ("two\nlines", "two\nlines"),
    ("two\r\nlines", "two\nlines"),
    ("\x1b[2J\rover", "\\x1b[2J\\rover"),
    ("\x9b2J \u202e", "\\x9b2J \\u202e"),
    ("caf\u00e9 \u2014 [/red]", "caf\u00e9 \u2014 [/red]"),
    ("10\u00a0%\tof\u202fit", "10 % of it"),
])
def test_plain_text_keeps_line_breaks_and_escapes_other_controls(text, shown):
    assert plain_text(text) == shown
    assert plain_text(shown) == shown  # text cleaned twice reads the same


def test_an_exception_is_described_on_one_short_line():
    described = describe_exception(ValueError("a\n\x1b[2J" + "x" * 500))
    assert described.startswith("ValueError: a\\n\\x1b[2J")
    assert "\n" not in described
    assert len(described) < 250
