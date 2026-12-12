"""Regenerates threshold_producer_outputs.json from the PRODUCERS (opensrm-56ks).

Not collected by pytest and not runnable from this repo's venv: it imports
nthlayer-workers, which nthlayer-bench does not depend on. Run it from the
workers checkout so the fixture is what the producer emits, not what bench
parses:

    cd ../nthlayer-workers && uv run python \\
        ../nthlayer-bench/tests/fixtures/generate_threshold_fixtures.py \\
        > ../nthlayer-bench/tests/fixtures/threshold_producer_outputs.json

Entries are the worked examples of opensrm spec/v2/AUTHORING.md §4.5;
samples are chosen to hit each status and reason of OPENSRM-CORE-v2
§5.5.6 (E1 breach, E3 not evaluable). Outcomes come from nthlayer-common's
evaluate_threshold (ThresholdOutcome.to_dict() is the assessment payload),
keys from workers' threshold_key, and breaching_bounds + summary from
workers' breach_readout (measure/thresholds/phase.py), which
threshold_breach_verdict (measure/verdict_shape.py) puts in
metadata.custom and subject.summary.
"""
import json

from nthlayer_common.manifest import (
    AtLeast,
    Missing,
    Samples,
    evaluate_threshold,
    threshold_from_v2_entry,
)
from nthlayer_workers.measure.thresholds.phase import breach_readout
from nthlayer_workers.measure.thresholds.state import threshold_key

SERVICE = "credit-decision"

CASES = {
    # segments: smb breaches (0.08 from overall), consumer has no data (E3),
    # enterprise within.
    "segments_breach": (
        {"type": "segments", "metric": "reversal_rate", "measurement": {"source": "lineage"},
         "segment_dimension": "customer_tier", "segment_values": ["enterprise", "smb", "consumer"],
         "bounds": {"maximum_variance_from_overall": 0.05}},
        Samples(overall=0.02, segments={"enterprise": 0.03, "smb": 0.10,
                                        "consumer": Missing("no_data")}),
    ),
    # feedback_latency: p50 within, p90 breach (Duration bound, seconds measured).
    "feedback_latency_breach": (
        {"type": "feedback_latency", "bounds": {"maximum_p50": "1h", "maximum_p90": "24h"}},
        Samples(bounds={"maximum_p50": 1800.0, "maximum_p90": 90000.0}),
    ),
    # audit_backlog breach decided from a lower bound (reason lower_bound).
    "audit_backlog_lower_bound": (
        {"type": "audit_backlog", "bounds": {"maximum_age": "24h"}},
        Samples(bounds={"maximum_age": AtLeast(172800.0)}),
    ),
    # calibration: no series defined -> not evaluable / no_data_source (E3).
    "calibration_not_evaluable": (
        {"type": "calibration", "measurement": {"bins": 10, "window": "30d"},
         "bounds": {"maximum_brier_score": 0.05}},
        Samples(bounds={"maximum_brier_score": Missing("no_data_source")}),
    ),
    # stability within.
    "stability_within": (
        {"type": "stability",
         "probe": {"frozen_input_set": "s3://probes/credit-decision-2026q1.jsonl",
                   "frequency": "daily"},
         "bounds": {"maximum_drift": 0.02}},
        Samples(bounds={"maximum_drift": 0.01}),
    ),
}

out = {}
for name, (entry, samples) in CASES.items():
    t = threshold_from_v2_entry(entry, where=name)
    outcome = evaluate_threshold(t, samples)
    case = {"threshold_key": threshold_key(SERVICE, t), "outcome": outcome.to_dict()}
    if outcome.status == "breach":
        bounds, summary = breach_readout(SERVICE, outcome)
        case["breaching_bounds"], case["summary"] = bounds, summary
    out[name] = case
print(json.dumps({"service": SERVICE, "cases": out}, indent=2, sort_keys=True))
