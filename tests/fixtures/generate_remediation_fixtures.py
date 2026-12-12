"""Regenerates remediation_producer_outputs.json from the PRODUCER (opensrm-5rjv).

Not collected by pytest and not runnable from this repo's venv: it imports
nthlayer-workers, which nthlayer-bench does not depend on. Run it from the
workers checkout so the fixture is what respond emits in worker mode, not
what bench parses:

    cd ../nthlayer-workers && uv run python \\
        ../nthlayer-bench/tests/fixtures/generate_remediation_fixtures.py \\
        > ../nthlayer-bench/tests/fixtures/remediation_producer_outputs.json

Each entry is the verdict dict respond submits to core (the ``data`` of the
CloudEvents envelope ``submit_verdict_to_core`` posts), produced by running
the real agent's ``execute`` in worker mode (``client=``, no safe-action
registry, as ``RespondModule._build_agents`` builds it) with only the LLM
call replaced by a canned structured response. Core stores that dict and
returns it with its derived outcome overlaid; tests apply
``tests/core_read.py`` for that step.

- ``remediation_proposed``: the model proposes an action and says no
  approval is needed; with no registry, worker mode forces approval, so the
  incident stops at AWAITING_APPROVAL (remediation.py, coordinator.py gate).
- ``remediation_no_action``: the model proposes nothing (proposed_action None).
- ``remediation_degraded``: the model call fails; the agent emits its
  degraded verdict (proposed_action and target both None).
- ``triage``: a triage verdict, the newest respond verdict when remediation
  has not run yet (or on a re-triage).
"""
import asyncio
import json
import sys
from datetime import UTC, datetime

import structlog
from nthlayer_common.api_client import APIResult

from nthlayer_workers.respond.agents.remediation import RemediationAgent
from nthlayer_workers.respond.agents.triage import TriageAgent
from nthlayer_workers.respond.types import IncidentContext, IncidentState

SERVICE = "payment-api"
ANCHOR = "vrd-anchor-breach"


class CapturingClient:
    """Stands in for CoreAPIClient.submit_verdict: keeps what respond posts."""

    def __init__(self) -> None:
        self.posted: list[dict] = []

    async def submit_verdict(self, envelope: dict) -> APIResult:
        self.posted.append(envelope["data"])
        return APIResult(ok=True, status_code=201, data={"id": envelope["data"]["id"]})


def _context() -> IncidentContext:
    now = datetime.now(UTC).isoformat()
    return IncidentContext(
        id="INC-2026-0001",
        state=IncidentState.REMEDIATING,
        created_at=now,
        updated_at=now,
        trigger_source="nthlayer-correlate",
        trigger_verdict_ids=[ANCHOR],
        topology={},
        verdict_chain=[ANCHOR],
        service=SERVICE,
    )


async def _run(agent, response: dict | None) -> dict:
    async def canned(system, user, model, max_retries=3):
        if response is None:
            raise TimeoutError("model call timed out")
        return json.dumps(response)

    agent._call_model_structured = canned
    agent._notify_slack = _no_slack
    await agent.execute(_context())
    (posted,) = agent._client.posted
    return posted


async def _no_slack(context) -> None:
    return None


def _remediation() -> RemediationAgent:
    return RemediationAgent(
        model="canned", max_tokens=256, client=CapturingClient(),
        safe_action_registry=None,
    )


async def main() -> dict:
    return {
        "remediation_proposed": await _run(_remediation(), {
            "proposed_action": "rollback", "target": SERVICE,
            "requires_human_approval": False, "reasoning": "Deploy correlates with the breach.",
            "confidence": 0.82,
        }),
        "remediation_no_action": await _run(_remediation(), {
            "proposed_action": None, "target": None, "reasoning": "No safe action fits.",
            "confidence": 0.4,
        }),
        "remediation_degraded": await _run(_remediation(), None),
        "triage": await _run(
            TriageAgent(model="canned", max_tokens=256, client=CapturingClient()),
            {"severity": 2, "blast_radius": [SERVICE], "reasoning": "Error rate breach.",
             "confidence": 0.7},
        ),
    }


if __name__ == "__main__":
    # respond logs through structlog, which prints to stdout by default;
    # keep stdout for the JSON.
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    print(json.dumps(asyncio.run(main()), indent=2, sort_keys=True))
