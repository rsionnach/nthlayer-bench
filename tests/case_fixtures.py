"""A core holding cases and the verdicts respond wrote on them.

Fixture provenance:

- what core holds: ``fixtures/case_producer_outputs.json``, written by
  ``fixtures/generate_case_fixtures.py`` running measure's, correlate's and
  respond's own code (its docstring names the scenarios);
- ``Core``: nthlayer-core store.py ``descendants_of`` (every verdict reached
  through ``parent_ids``, nearest first) over ``core_read.read_all``, and
  ``query_assessments`` (by service and kind, newest first, up to ``limit``).
"""
from __future__ import annotations

import copy
import json
from pathlib import Path
from unittest.mock import AsyncMock

from core_read import read_all
from nthlayer_common.api_client import APIResult, CoreAPIClient

_PRODUCED = json.loads(
    (Path(__file__).parent / "fixtures" / "case_producer_outputs.json").read_text())


def held(scenario: str) -> dict[str, list[dict]]:
    return copy.deepcopy(_PRODUCED[scenario])


def ok(data) -> APIResult:
    return APIResult(ok=True, status_code=200, data=data)


class Core:
    """Reads over ``held``; ``client`` counts and can replace each of them."""

    def __init__(self, scenario: str) -> None:
        rows = held(scenario)
        self.cases, self.verdicts, self.assessments = (
            rows["cases"], rows["verdicts"], rows["assessments"])
        self.client = AsyncMock(spec=CoreAPIClient)
        self.client.get_case.side_effect = self._get_case
        self.client.get_verdict.side_effect = self._get_verdict
        self.client.get_descendants.side_effect = self._get_descendants
        self.client.get_assessments.side_effect = self._get_assessments

    def of(self, case: dict, vtype: str) -> dict:
        """The verdict of ``vtype`` respond wrote on ``case``."""
        (verdict,) = [v for v in self.verdicts if v["type"] == vtype
                      and f"case-{v['subject']['ref']}" == case["id"]]
        return verdict

    async def _get_case(self, case_id):
        (case,) = [c for c in self.cases if c["id"] == case_id]
        return ok(case)

    async def _get_verdict(self, verdict_id):
        (verdict,) = [v for v in read_all(self.verdicts) if v["id"] == verdict_id]
        return ok(verdict)

    async def _get_descendants(self, verdict_id):
        found, nearest = [], {verdict_id}
        while nearest:
            nearest = {v["id"] for v in self.verdicts if nearest & set(v["parent_ids"])}
            nearest -= {v["id"] for v in found}
            found += [v for v in read_all(self.verdicts) if v["id"] in nearest]
        return ok(found)

    async def _get_assessments(self, *, service=None, kind=None, limit=100):
        rows = [a for a in self.assessments
                if service in (None, a["service"]) and kind in (None, a["kind"])]
        return ok(sorted(rows, key=lambda a: a["created_at"], reverse=True)[:limit])
