"""A core that two Benches decide on one case of [opensrm-o6c5].

``DecidingCore`` keeps the case, its chain and its leases, so that what one
Bench writes is what the other reads next. ``bench(name)`` is the client of
one Bench: in a process of its own each would have its own
``decision_lease.HOLDER``, so the name is added to the one they share here.

Traced to nthlayer-core, not to the Bench:

- leases: ``store.py`` ``acquire_named_lease`` and ``release_named_lease``
  (one holder until it expires by core's clock; the same holder renews), with
  core's own answers from ``fixtures/lease_answers.json``.
- the chain as read: ``core_read.read_all``; the override child:
  ``remediation_fixtures.override_child_for``.
- the writes' answers: as ``remediation_fixtures`` lists them.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from pathlib import Path

import httpx
from core_auth import WHOAMI
from core_read import read_all
from nthlayer_common.api_client import APIResult, CoreAPIClient
from remediation_fixtures import (
    ANCHOR_ID,
    CASE_ID,
    T0,
    a_case,
    anchor,
    override_child_for,
    produced,
)

from nthlayer_bench.sre.decision_lease import lease_name
from nthlayer_bench.sre.remediation_approve import build_approval_verdict, load_approve_target
from nthlayer_bench.sre.remediation_reject import build_reject_override, load_reject_target

NOW = T0 + timedelta(minutes=10)
LEASE_NAME = lease_name(CASE_ID)

ANSWERS = json.loads((Path(__file__).parent / "fixtures" / "lease_answers.json").read_text())


async def _through_the_client(name: str) -> APIResult:
    async def handle(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0)
        return httpx.Response(ANSWERS[name]["status"], text=ANSWERS[name]["body"])

    async with CoreAPIClient(base_url="http://core", max_retries=0) as client:
        client._client = httpx.AsyncClient(
            base_url="http://core", transport=httpx.MockTransport(handle))
        return await client.acquire_named_lease("n", "h", 1)


async def _read_all() -> dict[str, APIResult]:
    return {name: await _through_the_client(name) for name in ANSWERS}


# What common's client makes of each of core's answers.
LEASE = asyncio.run(_read_all())


def ok(data: object, status: int = 200) -> APIResult:
    return APIResult(ok=True, status_code=status, data=data)


class DecidingCore:
    def __init__(self) -> None:
        self.case = a_case()
        self.rows = [anchor(), produced("triage", 1), produced("remediation_proposed", 2)]
        self.remediation_id = self.rows[-1]["id"]
        self.now = 0.0  # core's clock, in seconds
        self.leases: dict[str, tuple[str, float]] = {}
        # Every call, in the order core took it: (bench, method).
        self.calls: list[tuple[str, str]] = []

    def bench(self, name: str) -> BenchClient:
        return BenchClient(self, name)

    def written(self) -> list[str]:
        """The decisions core holds on the proposal."""
        names = (f"approval-{self.remediation_id}", f"override-{self.remediation_id}")
        return [row["id"].split("-")[0] for row in self.rows if row["id"] in names]

    def live_holder(self, name: str) -> str | None:
        holder, expires = self.leases.get(name, (None, 0.0))
        return holder if expires > self.now else None


class BenchClient:
    """The calls a decision makes of ``CoreAPIClient``."""

    def __init__(self, core: DecidingCore, name: str) -> None:
        self.core = core
        self.name = name
        # Awaited before a call of that name reaches core.
        self.before: dict[str, asyncio.Event] = {}

    async def _call(self, method: str) -> None:
        await asyncio.sleep(0)
        if method in self.before:
            await self.before[method].wait()
        self.core.calls.append((self.name, method))

    async def whoami(self) -> APIResult:
        await self._call("whoami")
        return WHOAMI["open"]

    async def get_case(self, case_id: str) -> APIResult:
        await self._call("get_case")
        assert case_id == CASE_ID
        return ok(dict(self.core.case))

    async def get_verdict(self, verdict_id: str) -> APIResult:
        await self._call("get_verdict")
        assert verdict_id == ANCHOR_ID
        return ok(read_all(self.core.rows)[0])

    async def get_descendants(self, verdict_id: str) -> APIResult:
        await self._call("get_descendants")
        return ok(read_all(self.core.rows)[1:])

    async def get_verdicts(self, **query: object) -> APIResult:
        return ok([])

    async def acquire_named_lease(self, name: str, holder: str, ttl_seconds: int) -> APIResult:
        await self._call("acquire_named_lease")
        held = self.core.live_holder(name)
        if held not in (None, f"{holder}-{self.name}"):
            return LEASE["held"]
        self.core.leases[name] = (f"{holder}-{self.name}", self.core.now + ttl_seconds)
        return LEASE["granted" if held is None else "renewed"]

    async def release_named_lease(self, name: str, holder: str) -> APIResult:
        await self._call("release_named_lease")
        held = self.core.live_holder(name)
        if held is None:
            return LEASE["release_free"]
        if held != f"{holder}-{self.name}":
            return LEASE["release_held"]
        del self.core.leases[name]
        return LEASE["released"]

    async def submit_verdict(self, verdict: dict) -> APIResult:
        await self._call("submit_verdict")
        if any(row["id"] == verdict["id"] for row in self.core.rows):
            return APIResult(ok=False, status_code=409, error="conflict", detail={"id": verdict["id"]})
        self.core.rows.append(verdict)
        return ok({"id": verdict["id"]}, 201)

    async def apply_override(self, verdict_id: str, body: dict) -> APIResult:
        await self._call("apply_override")
        child = override_child_for(verdict_id, body)
        stored = [row for row in self.core.rows if row["id"] == child["id"]]
        if stored and stored != [child]:
            return APIResult(ok=False, status_code=409, error="conflict")
        if not stored:
            self.core.rows.append(child)
        return ok({"id": child["id"], "status": "overridden"})

    async def resolve_case(self, case_id: str, resolution_id: str) -> APIResult:
        await self._call("resolve_case")
        if self.core.case["state"] == "resolved":
            return APIResult(ok=False, status_code=409, error="already_resolved",
                             detail={"id": case_id, "resolution_id": self.core.case["resolution_id"]})
        self.core.case.update(state="resolved", resolution_id=resolution_id)
        return ok({"resolved": True, "resolution_id": resolution_id})


async def an_approval(bench: BenchClient):
    """What an operator confirms in the approve dialog, ready to send."""
    target = await load_approve_target(bench, CASE_ID)
    return target, build_approval_verdict(target, "go", now=NOW, reviewer=bench.name)


async def a_reject(bench: BenchClient):
    target = await load_reject_target(bench, CASE_ID)
    return target, build_reject_override(target, "no", now=NOW, reviewer=bench.name)
