"""Producer-traced remediation fixtures shared by the reject tests (opensrm-5rjv).

Fixture provenance:

- respond's verdicts: ``fixtures/remediation_producer_outputs.json``, written
  by ``fixtures/generate_remediation_fixtures.py`` running respond's own
  agents in worker mode. Only ``created_at`` is reset here, to order them.
- core's read of them (derived outcome): ``tests/core_read.py``, a copy of
  core's ``_with_derived``; core's override child: ``core_read.outcome_child``.
- the case: core's ``cases`` columns (nthlayer-core store.py schema), with
  the values respond's ``_create_case_for_incident`` sends (id
  ``case-<incident id>``, ``underlying_verdict`` the breach verdict).
- core's answers: nthlayer-core server.py ``post_verdict_override``
  (200 ``{"id", "status": "overridden"}``, 400 ``decision_id_mismatch``,
  404, 409 ``conflict``, 422 ``override_not_open`` or ``validation_error``)
  and ``put_case_resolve``
  (200 ``{"resolved", "resolution_id"}``, 409 ``already_resolved`` with the
  bound ``resolution_id`` in ``detail``), as CoreAPIClient wraps them.
- the operator note: bench's own producer, ``build_operator_note_verdict``.
- the child core stores for a Bench override: :func:`override_child_for`,
  core's ``post_verdict_override`` steps (ISO timestamp parsed,
  ``OverrideEvent(**body)``, ``build_override`` under core's
  ``OVERRIDE_PRIVACY``) feeding ``core_read.outcome_child``.
"""
from __future__ import annotations

import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from core_read import outcome_child, read_all
from nthlayer_common.overrides import OverrideEvent, OverridePrivacyConfig, build_override

from nthlayer_bench.sre.remediation_reject import RejectTarget

_PATH = Path(__file__).parent / "fixtures" / "remediation_producer_outputs.json"
_PRODUCED = json.loads(_PATH.read_text())

T0 = datetime(2026, 12, 12, 10, 0, tzinfo=timezone.utc)
ANCHOR_ID = "vrd-anchor-breach"
CASE_ID = "case-INC-2026-0001"


def at(minutes: int) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


def produced(name: str, minutes: int) -> dict:
    """One respond verdict as respond posted it, stamped ``T0 + minutes``."""
    v = copy.deepcopy(_PRODUCED[name])
    v["created_at"] = at(minutes)
    return v


def anchor() -> dict:
    """The breach verdict the case anchors on: measure's, not respond's."""
    return {
        "id": ANCHOR_ID, "version": 1, "created_at": at(0), "type": "quality_breach",
        "producer": {"system": "nthlayer-measure"},
        "subject": {"type": "evaluation", "ref": "payment-api", "summary": "breach",
                    "service": "payment-api"},
        "judgment": {"action": "flag", "confidence": 1.0},
        "service": "payment-api", "parent_ids": [], "relations": [],
    }


def a_case(state: str = "pending", **overrides) -> dict:
    case = {
        "id": CASE_ID, "kind": "incident", "priority": "P2", "state": state,
        "created_at": at(0), "underlying_verdict": ANCHOR_ID,
        "service": "payment-api", "briefing": "breach", "lease_holder": None,
        "lease_expires_at": None, "resolution_id": None,
    }
    case.update(overrides)
    return case


def chain(*rows: dict) -> list[dict]:
    """``rows`` as core reads them back."""
    return read_all([anchor(), *rows])


def proposed_target(remediation: dict) -> RejectTarget:
    return RejectTarget(
        case_id=CASE_ID,
        remediation_id=remediation["id"],
        decision_id=remediation["id"],
        service="payment-api",
        proposed_action="rollback",
        target="payment-api",
        confidence=0.82,
    )

# nthlayer-core server.py OVERRIDE_PRIVACY: core trusts the wire.
CORE_OVERRIDE_PRIVACY = OverridePrivacyConfig(pre_redacted=True, exclude_reason=False)


def override_child_for(remediation_id: str, body: dict) -> dict:
    """The ``override-<id>`` child core writes when it accepts ``body``."""
    parsed = dict(body, timestamp=datetime.fromisoformat(body["timestamp"]))
    override = build_override(OverrideEvent(**parsed), CORE_OVERRIDE_PRIVACY)
    return outcome_child(remediation_id, "overridden", created_at=body["timestamp"],
                         service=body["service"], override=override)
