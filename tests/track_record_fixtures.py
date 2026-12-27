"""A core holding respond's proposals, for the track record tests.

Fixture provenance:

- proposals and escalations: respond's own verdicts
  (``remediation_fixtures.produced``), with the id, stamp, action, confidence
  and service changed where a test needs to tell them apart.
- decisions: what the Bench writes (``build_approval_verdict``; core's
  override child for ``build_reject_override``).
- ``Core``: nthlayer-core store.py ``query_verdicts`` (``created_after`` and
  ``created_before`` both inclusive, ordered by ``created_at`` then ``id``,
  newest first) with server.py's ``LIMIT_CAP`` of 1000, over
  ``core_read.read_all``; ``ancestors_of`` over ``parent_ids``, the verdict
  itself not included; ``query_cases`` by service. Stamps are compared as
  instants, core storing them normalised to UTC.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core_read import read_all
from nthlayer_common.api_client import APIResult
from remediation_fixtures import override_child_for, produced

from nthlayer_bench.sre.remediation_approve import ApproveTarget, build_approval_verdict
from nthlayer_bench.sre.remediation_reject import RejectTarget, build_reject_override

NOW = datetime(2026, 12, 27, 12, 0, tzinfo=timezone.utc)
LIMIT_CAP = 1000


def ago(**span) -> datetime:
    return NOW - timedelta(**span)


def proposal(
    vid: str, *, made: datetime = NOW - timedelta(hours=1), action: str = "rollback",
    confidence: float = 0.82, service: str = "payment-api", parents: tuple[str, ...] = (),
) -> dict:
    verdict = produced("remediation_proposed", 0)
    verdict.update(id=vid, created_at=made.isoformat(), service=service, parent_ids=list(parents))
    verdict["metadata"]["custom"]["proposed_action"] = action
    verdict["judgment"]["confidence"] = confidence
    return verdict


def approval(remediation_id: str, *, by: str = "alice",
             at: datetime = NOW - timedelta(minutes=30)) -> dict:
    target = ApproveTarget(case_id="case-1", remediation_id=remediation_id,
                           proposed_action="rollback", target="payment-api", service="payment-api")
    return build_approval_verdict(target, "", now=at, reviewer=by)


def rejection(remediation_id: str, *, by: str = "alice",
              at: datetime = NOW - timedelta(minutes=30)) -> dict:
    target = RejectTarget(case_id="case-1", remediation_id=remediation_id, decision_id=remediation_id,
                          service="payment-api", proposed_action="rollback", target="payment-api",
                          confidence=0.82)
    return override_child_for(remediation_id, build_reject_override(target, "", now=at, reviewer=by))


def ok(data) -> APIResult:
    return APIResult(ok=True, status_code=200, data=data)


def _instant(stamp: str) -> datetime:
    return datetime.fromisoformat(stamp)


class Core:
    """The reads the track record makes, over ``rows`` in stored order."""

    def __init__(self, *rows: dict, cases: tuple[dict, ...] = ()) -> None:
        self.rows = list(rows)
        self.cases = list(cases)
        self.queries: list[dict] = []

    async def get_verdicts(self, *, service=None, verdict_type=None, created_after=None,
                           created_before=None, limit=100, order=None) -> APIResult:
        self.queries.append({"type": verdict_type, "after": created_after,
                             "before": created_before, "limit": limit})
        rows = [
            v for v in read_all(self.rows)
            if v["type"] == verdict_type
            and (created_after is None or _instant(v["created_at"]) >= _instant(created_after))
            and (created_before is None or _instant(v["created_at"]) <= _instant(created_before))
        ]
        rows.sort(key=lambda v: (_instant(v["created_at"]), v["id"]), reverse=True)
        return ok(rows[:min(limit, LIMIT_CAP)])

    async def get_ancestors(self, verdict_id: str, max_hops=None) -> APIResult:
        by_id = {v["id"]: v for v in self.rows}
        found: list[str] = []
        frontier = [verdict_id]
        while frontier:
            for parent in by_id.get(frontier.pop(0), {}).get("parent_ids") or []:
                if parent in by_id and parent not in found:
                    found.append(parent)
                    frontier.append(parent)
        return ok([by_id[v] for v in found])

    async def get_cases(self, *, state=None, priority=None, service=None, limit=100) -> APIResult:
        return ok([c for c in self.cases if service is None or c["service"] == service][:limit])
