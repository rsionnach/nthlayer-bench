"""Regenerates case_producer_outputs.json from the PRODUCERS (opensrm-dolg).

Not collected by pytest and not runnable from this repo's venv: it imports
nthlayer-workers, which nthlayer-bench does not depend on. Run it with the
workers' own interpreter, so that the fixture is what core would hold, not
what the Bench reads:

    cd ../nthlayer-workers && PYTHONDONTWRITEBYTECODE=1 .venv/bin/python \\
        ../nthlayer-bench/tests/fixtures/generate_case_fixtures.py \\
        > ../nthlayer-bench/tests/fixtures/case_producer_outputs.json

Each entry is what one in-memory core holds after the real modules have run
against it, ``{"cases", "verdicts", "assessments"}``:

- breaches: measure's ``slo_breach_verdict`` and observe's
  ``results_to_assessments``;
- the snapshot: ``CorrelateSessionModule._build_snapshot``, reading a manifest
  (core's ``catalogue.manifest_to_dict`` shape, ``ownership`` included) and two
  changes (common's ``change_to_dict`` shape);
- the cases and respond's verdicts: ``RespondModule.process_cycle``, with only
  the model's answers canned.

The scenarios:

- ``ordinary``: one snapshot of one breach, so one incident.
- ``shared_breach``: the fallback opened an incident on the first breach before
  correlate's snapshot of it and a second one arrived. respond opens another
  incident for the second, and anchors its case on the snapshot's first breach:
  two cases, one ``underlying_verdict``. The model proposes ``rollback`` on the
  first and ``scale_up`` on the second.
- ``infrastructure``: an SLO breach only observe saw. No breach verdict exists,
  so the case is anchored on respond's own triage verdict.
- ``approved_and_run``, ``approved_and_failed``: ``ordinary``, then an operator's
  approval, then respond with its approved-actions switch on. The action's
  handler, canned, succeeds and is verified, or fails. The outcome respond asks
  core to record afterwards is core's own row, and is not held.
- ``triage_failed``, ``investigation_failed``, ``communication_failed``,
  ``remediation_failed``: the model does not answer that agent. respond escalates
  and runs no later step; investigation and communication are one step, and
  ``investigation_and_communication_failed`` is both.
- ``infrastructure_triage_failed``: ``infrastructure``, the model not answering
  triage. The case is anchored on that failure.
"""
import asyncio
import json
import sys
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock

import structlog
from nthlayer_common.api_client import APIResult
from nthlayer_common.verdicts import create
from nthlayer_common.verdicts import to_dict as verdict_to_dict

from nthlayer_workers.correlate.session import CorrelationDomain, SessionWindow
from nthlayer_workers.correlate.worker import (
    CorrelateSessionModule,
    assessment_to_event,
    verdict_to_event,
)
from nthlayer_workers.measure.verdict_shape import slo_breach_verdict
from nthlayer_workers.observe.assessment import to_dict
from nthlayer_workers.observe.slo.collector import SLOResult, results_to_assessments
from nthlayer_workers.respond.config import RespondConfig
from nthlayer_workers.respond.safe_actions.registry import SafeAction, SafeActionRegistry
from nthlayer_workers.respond.types import AgentRole
from nthlayer_workers.respond.worker import RespondModule

SERVICE = "payment-api"
NOW = datetime.now(UTC)
MANIFEST = {
    "name": SERVICE, "team": "payments", "tier": "critical", "type": "api",
    "namespace": "default", "source_format": "opensrm",
    "slos": [
        {"name": "availability", "target": 99.9, "slo_type": "availability", "window": "30d",
         "indicator_query": 'sum(rate(http_requests_total{service="payment-api",code!~"5.."}[5m]))'},
        {"name": "reversal_rate", "target": 0.05, "slo_type": "judgment", "window": "7d"},
    ],
    "judgment_thresholds": [], "dependencies": [],
    "ownership": {"runbook": "https://runbooks.example.com/payment-api",
                  "documentation": "https://docs.example.com/payment-api"},
}


def _ok(data, status: int = 200) -> APIResult:
    return APIResult(ok=True, status_code=status, data=data)


class Core(AsyncMock):
    """What the modules write, given back when they read."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.held = {"cases": [], "verdicts": [], "assessments": []}

    async def get_manifest(self, _service):
        return _ok(MANIFEST)

    async def get_changes(self, **_query):
        changes = [
            {"id": f"chg-{n}", "service": SERVICE, "change_type": "deploy",
             "occurred_at": (NOW - timedelta(minutes=minutes)).isoformat(),
             "environment": "production", "summary": f"deploy {n}", "source": "ci"}
            for n, minutes in ((1, 25), (2, 18))]
        return _ok({"changes": changes, "truncated": False, "next_offset": None})

    async def get_assessments(self, *, kind=None, **_query):
        return _ok([a for a in self.held["assessments"] if a["kind"] == kind])

    async def get_verdicts(self, *, verdict_type=None, **_query):
        return _ok([v for v in self.held["verdicts"] if v["type"] == verdict_type])

    async def get_verdict(self, verdict_id):
        for verdict in self.held["verdicts"]:
            if verdict["id"] == verdict_id:
                return _ok(verdict)
        return APIResult(ok=False, status_code=404, error="not_found")

    async def get_descendants(self, verdict_id):
        return _ok([v for v in self.held["verdicts"] if verdict_id in v["parent_ids"]])

    async def create_case(self, case):
        self.held["cases"].append({**case, "state": "pending", "priority": "P1"})
        return _ok({"id": case["id"]}, 201)

    async def submit_verdict(self, envelope):
        self.held["verdicts"].append(envelope["data"])
        return _ok({"id": envelope["data"]["id"]}, 201)


def _breach(name: str) -> dict:
    """measure's verdict, stamped 15 minutes ago: past respond's fallback wait."""
    verdict = slo_breach_verdict(
        verdict_id=f"vrd-breach-{name}", service=SERVICE, slo_name="reversal_rate",
        slo_key=f"{SERVICE}:reversal_rate", severity="critical", judgment_type="reversal_rate",
        target=0.05, current_value=0.12, evaluation_id=None)
    verdict["created_at"] = (NOW - timedelta(minutes=15)).isoformat()
    return verdict


def _slo_status() -> dict:
    (assessment,) = [to_dict(a) for a in results_to_assessments([
        SLOResult(name="availability", objective=99.9, window="30d", total_budget_minutes=43.2,
                  current_sli=82.0, status="EXHAUSTED")], SERVICE)]
    assessment["created_at"] = (NOW - timedelta(minutes=14)).isoformat()
    return assessment


async def _snapshot(core: Core, *events) -> dict:
    window = SessionWindow(domain=CorrelationDomain(SERVICE, "production"))
    window.events = list(events)
    window.opened_at = NOW - timedelta(minutes=15)
    return await CorrelateSessionModule(client=core)._build_snapshot(window)


def _respond(core: Core) -> RespondModule:
    module = RespondModule(client=core, config=RespondConfig())
    module._agents = module._build_agents()
    _answer(module, action="rollback")
    return module


def _answer(module: RespondModule, *, action: str) -> None:
    """What the model says at each step from now on."""
    answers = {
        AgentRole.TRIAGE: {
            "severity": 2, "blast_radius": [SERVICE], "affected_slos": ["reversal_rate"],
            "assigned_team": "payments", "reasoning": f"Reversals doubled; {action} may help.", "confidence": 0.7},
        AgentRole.INVESTIGATION: {
            "hypotheses": [{"description": "deploy 2 changed the model", "confidence": 0.8,
                            "evidence": ["deploy 2"], "change_candidate": None}],
            "root_cause": "deploy 2 changed the model", "root_cause_confidence": 0.8,
            "reasoning": "The breach began after deploy 2."},
        AgentRole.COMMUNICATION: {
            "updates": [{"channel": "slack", "content": "Investigating.",
                         "update_type": "initial"}],
            "reasoning": "First update.", "confidence": 0.7},
        AgentRole.REMEDIATION: {
            "proposed_action": action, "target": SERVICE, "risk_assessment": "low",
            "requires_human_approval": True, "reasoning": f"{action} is safe.", "confidence": 0.82},
    }
    for role, agent in module._agents.items():
        agent._call_model_structured = AsyncMock(return_value=json.dumps(answers[role]))


async def ordinary() -> dict:
    core, breach = Core(), _breach("1")
    core.held["verdicts"].append(breach)
    core.held["assessments"].append(await _snapshot(
        core, verdict_to_event(breach), assessment_to_event(_slo_status())))
    await _respond(core).process_cycle()
    return core.held


async def shared_breach() -> dict:
    core, first, second = Core(), _breach("1"), _breach("2")
    respond = _respond(core)
    core.held["verdicts"].append(first)
    await respond.process_cycle()
    core.held["verdicts"].append(second)
    core.held["assessments"].append(await _snapshot(
        core, verdict_to_event(first), verdict_to_event(second)))
    _answer(respond, action="scale_up")
    await respond.process_cycle()
    return core.held


async def infrastructure() -> dict:
    core = Core()
    core.held["assessments"].append(await _snapshot(core, assessment_to_event(_slo_status())))
    await _respond(core).process_cycle()
    return core.held


async def _approved(result: dict) -> dict:
    """``ordinary``, its proposal approved and run, the handler giving ``result``."""
    core, breach = Core(), _breach("1")
    core.held["verdicts"].append(breach)
    core.held["assessments"].append(await _snapshot(core, verdict_to_event(breach)))
    respond = _respond(core)
    respond.execute_approved_actions = True
    await respond.process_cycle()

    async def handler(target, context, **_kwargs) -> dict:
        return result

    respond._registry = SafeActionRegistry(cooldowns=respond._cooldowns)
    respond._registry.register(SafeAction(
        name="rollback", description="Roll back", target_type="service", requires_approval=True,
        cooldown_seconds=300, handler=handler))
    (proposal,) = [v for v in core.held["verdicts"] if v["type"] == "remediation"]
    approval = create(
        subject={"type": "custom", "ref": proposal["id"], "summary": "approved"},
        judgment={"action": "approve", "confidence": 1.0, "reasoning": "approved"},
        producer={"system": "nthlayer-bench"})
    approval.id, approval.verdict_type = f"approval-{proposal['id']}", "approval"
    approval.parent_ids = [proposal["id"]]
    # recorded_by: core's stamp, without which respond does not count it.
    core.held["verdicts"].append({**verdict_to_dict(approval), "recorded_by": "operator-1"})
    await respond.process_cycle()
    return core.held


async def approved_and_run() -> dict:
    return await _approved({"success": True, "detail": "rolled back", "verified": True,
                            "verification_detail": "Verified: error rate low"})


async def approved_and_failed() -> dict:
    return await _approved({"success": False, "detail": "the deploy API answered 500"})


async def _failed(*roles: AgentRole) -> dict:
    core, breach = Core(), _breach("1")
    core.held["verdicts"].append(breach)
    core.held["assessments"].append(await _snapshot(core, verdict_to_event(breach)))
    return await _run_without(core, *roles)


async def _run_without(core: Core, *roles: AgentRole) -> dict:
    respond = _respond(core)
    for role in roles:
        respond._agents[role]._call_model_structured = AsyncMock(
            side_effect=TimeoutError("the model did not answer"))
    await respond.process_cycle()
    return core.held


async def triage_failed() -> dict:
    return await _failed(AgentRole.TRIAGE)


async def investigation_failed() -> dict:
    return await _failed(AgentRole.INVESTIGATION)


async def communication_failed() -> dict:
    return await _failed(AgentRole.COMMUNICATION)


async def remediation_failed() -> dict:
    return await _failed(AgentRole.REMEDIATION)


async def investigation_and_communication_failed() -> dict:
    return await _failed(AgentRole.INVESTIGATION, AgentRole.COMMUNICATION)


async def infrastructure_triage_failed() -> dict:
    core = Core()
    core.held["assessments"].append(await _snapshot(core, assessment_to_event(_slo_status())))
    return await _run_without(core, AgentRole.TRIAGE)


async def main() -> dict:
    scenarios = (ordinary, shared_breach, infrastructure,
                 approved_and_run, approved_and_failed, triage_failed, investigation_failed,
                 communication_failed, remediation_failed,
                 investigation_and_communication_failed, infrastructure_triage_failed)
    return {s.__name__: await s() for s in scenarios}


if __name__ == "__main__":
    # respond logs through structlog, which prints to stdout by default;
    # keep stdout for the JSON.
    structlog.configure(logger_factory=structlog.PrintLoggerFactory(file=sys.stderr))
    print(json.dumps(asyncio.run(main()), indent=2, sort_keys=True))
