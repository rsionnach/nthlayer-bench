"""x and a ask core who the operator is before anything else [opensrm-hz6y].

Core's answers are its own (``core_auth``); the case is
``remediation_fixtures``'. Assertions are on the screen stack, the calls to
core and ``last_refusal``, never on rendered text.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from core_auth import WHOAMI
from nthlayer_common.api_client import APIResult, CoreAPIClient
from remediation_fixtures import CASE_ID, a_case, chain, produced

from nthlayer_bench.app import BenchApp
from nthlayer_bench.screens.approve_proposal import ApproveProposalScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.reject_proposal import RejectProposalScreen
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.operator_check import Refusal, check_operator, refusal_message
from nthlayer_bench.sre.operator_identity import OperatorIdentity, operator_identity

ALICE = operator_identity("alice")
UNNAMED = operator_identity("operator")
DIALOGS = {"a": ApproveProposalScreen, "x": RejectProposalScreen}


def _core(whoami: str) -> AsyncMock:
    rows = chain(produced("triage", 1), produced("remediation_proposed", 2))
    client = AsyncMock(spec=CoreAPIClient)
    client.whoami.return_value = WHOAMI[whoami]
    client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case())
    client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=rows[0])
    client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=rows[1:])
    client.submit_verdict.return_value = APIResult(ok=True, status_code=201, data={"id": "x"})
    client.apply_override.return_value = APIResult(
        ok=True, status_code=200, data={"status": "overridden"})
    client.resolve_case.return_value = APIResult(ok=True, status_code=200, data={"resolved": True})
    return client


@pytest.fixture
def run():
    """Open the case in a real BenchApp of ``named`` against ``client``."""
    async def _run(client, steps, *, named: OperatorIdentity) -> CaseDetailScreen:
        app = BenchApp(core_url="http://core", identity=named)
        app._client = client
        screen = CaseDetailScreen(client, CASE_ID)
        # What the panels show does not matter here.
        down = AsyncMock(side_effect=CoreUnreachableError({}))
        with (
            patch("nthlayer_bench.app.httpx.AsyncClient"),
            patch("nthlayer_bench.widgets.case_bench.fetch_case_bench", down),
            patch("nthlayer_bench.widgets.case_brief.build_paging_brief", down),
        ):
            async with app.run_test() as pilot:
                await app.push_screen(screen)
                await _settle(pilot)
                await steps(app, screen, pilot)
        return screen
    return _run


async def _settle(pilot) -> None:
    for _ in range(5):
        await pilot.pause()


async def _decide(pilot, key: str) -> None:
    await pilot.press(key)
    await _settle(pilot)
    await pilot.press("enter")
    await _settle(pilot)


def _reviewer(client: AsyncMock, key: str) -> str:
    if key == "a":
        ((verdict,), _) = client.submit_verdict.await_args
        return verdict["metadata"]["custom"]["reviewer"]
    ((_, body), _) = client.apply_override.await_args
    return body["reviewer"]


@pytest.mark.parametrize("key", ["a", "x"])
@pytest.mark.parametrize(("whoami", "named", "reviewer"), [
    ("token_operator", ALICE, "alice-oncall"),
    ("token_operator", UNNAMED, "alice-oncall"),
    ("open", ALICE, ALICE.recorded),
    ("absent", ALICE, ALICE.recorded),
])
async def test_the_reviewer_is_the_principal_when_core_authenticates(
    run, key, whoami, named, reviewer,
):
    client = _core(whoami)

    async def steps(app, screen, pilot):
        await _decide(pilot, key)

    screen = await run(client, steps, named=named)
    assert _reviewer(client, key) == reviewer
    assert screen.last_refusal is None


async def test_a_writer_s_token_may_reject(run):
    """Core lets any role that can write override; only an approval takes more."""
    client = _core("token_writer")

    async def steps(app, screen, pilot):
        await _decide(pilot, "x")

    await run(client, steps, named=ALICE)
    assert _reviewer(client, "x") == "workers"


@pytest.mark.parametrize(("key", "whoami", "named", "refusal"), [
    ("a", "open", UNNAMED, Refusal.UNNAMED_OPERATOR),
    ("x", "open", UNNAMED, Refusal.UNNAMED_OPERATOR),
    ("a", "token_writer", ALICE, Refusal.NOT_ALLOWED),
    ("x", "token_reader", ALICE, Refusal.NOT_ALLOWED),
    ("a", "no_token", ALICE, Refusal.UNKNOWN_OPERATOR),
    ("x", "unknown_token", ALICE, Refusal.UNKNOWN_OPERATOR),
])
async def test_a_refused_decision_opens_no_dialog_and_sends_nothing(
    run, key, whoami, named, refusal,
):
    client = _core(whoami)

    async def steps(app, screen, pilot):
        before = len(app._notifications)
        await pilot.press(key)
        await _settle(pilot)
        assert app.screen is screen
        assert len(app._notifications) == before + 1
        # The case is free again, and core is asked afresh: a token core
        # accepts by then is enough.
        client.whoami.return_value = WHOAMI["token_operator"]
        await pilot.press(key)
        await _settle(pilot)
        assert isinstance(app.screen, DIALOGS[key])
        assert screen.last_refusal is None

    async def refused(app, screen, pilot):
        await pilot.press(key)
        await _settle(pilot)
        assert screen.last_refusal is refusal
        check = await check_operator(client, named)
        (toast,) = app._notifications
        assert toast.message == refusal_message(refusal, check, approving=key == "a")

    await run(client, refused, named=named)
    await run(client, steps, named=named)
    client.submit_verdict.assert_not_awaited()
    client.apply_override.assert_not_awaited()
    client.resolve_case.assert_not_awaited()


@pytest.mark.parametrize("key", ["a", "x"])
async def test_a_refusal_keeps_the_decision_core_did_not_confirm(run, key):
    """It is replayed as it was sent once core answers who the operator is."""
    client = _core("token_operator")
    lost = APIResult(ok=False, status_code=0, error="connection_failed")
    write = client.submit_verdict if key == "a" else client.apply_override
    stored = write.return_value
    write.return_value = lost

    async def steps(app, screen, pilot):
        await _decide(pilot, key)
        client.whoami.return_value = lost
        await pilot.press(key)
        await _settle(pilot)
        assert screen.last_refusal is Refusal.UNKNOWN_OPERATOR
        assert screen.has_pending_approval if key == "a" else screen.has_pending_reject
        client.whoami.return_value = WHOAMI["token_operator"]
        write.return_value = stored
        await pilot.press(key)
        await _settle(pilot)
        assert app.screen is screen

    await run(client, steps, named=ALICE)
    first, second = write.await_args_list
    assert first == second


async def test_the_header_follows_what_a_decision_learns(run):
    client = _core("token_operator")

    async def steps(app, screen, pilot):
        assert app.identity == ALICE
        await pilot.press("a")
        await _settle(pilot)
        assert app.identity == OperatorIdentity("alice-oncall", "alice-oncall")

    await run(client, steps, named=ALICE)
