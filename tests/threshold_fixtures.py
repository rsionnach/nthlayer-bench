"""Producer-shaped judgment-threshold fixtures (opensrm-56ks).

The outcome, threshold key, breaching_bounds and summary of each case are
read from ``fixtures/threshold_producer_outputs.json``, which
``fixtures/generate_threshold_fixtures.py`` writes by running the
producers themselves (nthlayer-common's evaluate_threshold, workers'
threshold_key and breach_readout) on the worked examples of opensrm
spec/v2/AUTHORING.md §4.5. Nothing here is derived from bench's parser.

The two wrappers below copy the producers' envelopes:

- :func:`evaluation_assessment` — workers measure/thresholds/phase.py
  ``_evaluate``: ``{"id", "created_at", "kind", "service", "data":
  {"threshold_key", "outcome"}}``, stored and served verbatim by core
  (store.put_assessment / query_assessments);
- :func:`breach_verdict` — workers measure/verdict_shape.py
  ``threshold_breach_verdict``, built with the same nthlayer-common
  ``verdicts.create`` / ``to_dict`` it uses.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

from nthlayer_common.verdicts import Relation, create, to_dict

_PATH = Path(__file__).parent / "fixtures" / "threshold_producer_outputs.json"
_DATA = json.loads(_PATH.read_text())

SERVICE: str = _DATA["service"]


def case(name: str) -> dict:
    """A deep copy of one generated case, safe to mutate."""
    return copy.deepcopy(_DATA["cases"][name])


def evaluation_assessment(
    name: str,
    *,
    assessment_id: str | None = None,
    created_at: str = "2026-12-12T10:00:00+00:00",
    service: str = SERVICE,
) -> dict:
    c = case(name)
    return {
        "id": assessment_id or f"jte-{service}-{c['outcome']['type']}-0001",
        "created_at": created_at,
        "kind": "judgment_threshold_evaluation",
        "service": service,
        "data": {"threshold_key": c["threshold_key"], "outcome": c["outcome"]},
    }


def breach_verdict(
    name: str,
    *,
    verdict_id: str | None = None,
    created_at: str = "2026-12-12T10:00:01+00:00",
) -> dict:
    c = case(name)
    threshold_type = c["outcome"]["type"]
    verdict = create(
        subject={"type": "evaluation", "ref": c["threshold_key"],
                 "summary": c["summary"], "service": SERVICE},
        judgment={"action": "flag", "confidence": 1.0},
        producer={"system": "nthlayer-measure"},
        metadata={"custom": {
            "threshold_key": c["threshold_key"], "threshold_type": threshold_type,
            "severity": "high", "outcome": c["outcome"],
            "breaching_bounds": c["breaching_bounds"],
        }},
    )
    verdict.id = verdict_id or f"vrd-tbreach-{SERVICE}-{threshold_type}-0001"
    verdict.verdict_type = "quality_breach"
    verdict.service = SERVICE
    verdict.relations = [Relation(kind="evidence", id=f"jte-{SERVICE}-{threshold_type}-0001",
                                  target_kind="assessment")]
    out = to_dict(verdict)
    out["created_at"] = created_at
    return out
