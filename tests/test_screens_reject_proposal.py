"""Tests for the reject-proposal flow on CaseDetailScreen (opensrm-5rjv).

Fixture provenance: ``tests/remediation_fixtures.py``. Assertions are on
structured state (the screen stack, client calls and their arguments,
``last_reject_outcome``), never on rendered text.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from nthlayer_common.api_client import APIResult, CoreAPIClient
from datetime import timedelta

from remediation_fixtures import T0, CASE_ID, a_case, chain, override_child_for, produced
from textual.app import App, ComposeResult
from textual.widgets import Static

from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.reject_proposal import RejectProposalScreen
from nthlayer_bench.sre.brief import PagingBrief
from nthlayer_bench.sre.remediation_reject import (
    RejectOutcome,
    build_reject_override,
    reject_target,
)

OK_OVERRIDE = APIResult(ok=True, status_code=200, data={"status": "overridden"})
OK_RESOLVE = APIResult(ok=True, status_code=200, data={"resolved": True})


class _Harness(App):
    def __init__(self, screen: CaseDetailScreen) -> None:
        super().__init__()
        self._screen = screen

    def compose(self) -> ComposeResult:
        return iter([])

    def on_mount(self) -> None:
        self.push_screen(self._screen)


def _client(rows: list[dict], *, case: dict | None = None,
            override: list[APIResult] | None = None,
            resolve: list[APIResult] | None = None) -> AsyncMock:
    client = AsyncMock(spec=CoreAPIClient)
    client.get_case.return_value = APIResult(ok=True, status_code=200, data=case or a_case())
    client.get_verdict.return_value = APIResult(ok=True, status_code=200, data=rows[0])
    client.get_descendants.return_value = APIResult(ok=True, status_code=200, data=rows[1:])
    client.apply_override.side_effect = override or [OK_OVERRIDE]
    client.resolve_case.side_effect = resolve or [OK_RESOLVE]
    return client


def _brief() -> PagingBrief:
    return PagingBrief(case_id=CASE_ID, service="payment-api", severity=2,
                       summary="breach", state="remediation_proposed")


def _proposal_rows() -> list[dict]:
    return chain(produced("triage", 1), produced("remediation_proposed", 2))


async def _run(client, steps, *, operator: str | None = None):
    screen = CaseDetailScreen(client, CASE_ID)
    app = _Harness(screen)
    if operator is not None:
        app.operator = operator  # as BenchApp holds it (opensrm-4ohq)
    with patch("nthlayer_bench.widgets.case_brief.build_paging_brief",
               new=AsyncMock(return_value=_brief())):
        async with app.run_test() as pilot:
            await pilot.pause()
            await steps(app, screen, pilot)
    return screen


async def _confirm(pilot, reason: str) -> None:
    await pilot.press("x")
    await pilot.pause()
    for ch in reason:
        await pilot.press(ch)
    await pilot.press("enter")
    await pilot.pause()
    await pilot.pause()


@pytest.mark.asyncio
async def test_confirm_overrides_then_resolves():
    rows = _proposal_rows()
    rem = rows[-1]
    client = _client(rows)

    async def steps(app, screen, pilot):
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)
        proposal = app.screen.query_one("#reject-proposal", Static)
        assert proposal._render_markup is False
        for ch in "no":
            await pilot.press(ch)
        await pilot.press("enter")
        await pilot.pause()
        await pilot.pause()
        assert app.screen is screen

    screen = await _run(client, steps)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    (verdict_id, body), _ = client.apply_override.await_args
    assert verdict_id == rem["id"]
    assert (body["corrected_action"], body["reason"], body["decision_id"]) == ("reject", "no", rem["id"])
    client.resolve_case.assert_awaited_once_with(CASE_ID, f"override-{rem['id']}")


@pytest.mark.asyncio
async def test_escape_writes_nothing():
    client = _client(_proposal_rows())

    async def steps(app, screen, pilot):
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is screen

    screen = await _run(client, steps)
    client.apply_override.assert_not_awaited()
    client.resolve_case.assert_not_awaited()
    assert screen.last_reject_outcome is None


@pytest.mark.asyncio
async def test_ineligible_case_opens_no_dialog():
    client = _client(chain(produced("remediation_proposed", 1), produced("triage", 2)))

    async def steps(app, screen, pilot):
        await pilot.press("x")
        await pilot.pause()
        assert app.screen is screen

    await _run(client, steps)
    client.apply_override.assert_not_awaited()


@pytest.mark.asyncio
async def test_unreadable_case_opens_no_dialog():
    client = _client(_proposal_rows())
    client.get_case.return_value = APIResult(ok=False, status_code=404, error="not_found")

    async def steps(app, screen, pilot):
        await pilot.press("x")
        await pilot.pause()
        assert app.screen is screen

    await _run(client, steps)
    client.apply_override.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize(("override", "resolve", "first"), [
    ([APIResult(ok=False, status_code=0, error="connection_failed"), OK_OVERRIDE],
     [OK_RESOLVE], RejectOutcome.UNREACHABLE),
    ([OK_OVERRIDE, OK_OVERRIDE],
     [APIResult(ok=False, status_code=0, error="connection_failed"), OK_RESOLVE],
     RejectOutcome.CASE_NOT_RESOLVED),
])
async def test_retry_replays_the_same_body(override, resolve, first):
    client = _client(_proposal_rows(), override=override, resolve=resolve)

    async def steps(app, screen, pilot):
        await _confirm(pilot, "no")
        assert screen.last_reject_outcome is first
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        # The retry needs no second confirmation.
        assert app.screen is screen

    screen = await _run(client, steps)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    bodies = [call.args[1] for call in client.apply_override.await_args_list]
    assert len(bodies) == 2
    assert bodies[0] == bodies[1]


@pytest.mark.asyncio
async def test_refused_reject_is_not_retried():
    client = _client(_proposal_rows(),
                     override=[APIResult(ok=False, status_code=409, error="conflict")])

    async def steps(app, screen, pilot):
        await _confirm(pilot, "")
        assert screen.last_reject_outcome is RejectOutcome.OVERRIDE_CONFLICT
        # A later x reads the case again; the proposal still reads pending
        # here, so the dialog opens rather than a replay being sent.
        await pilot.press("x")
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)

    await _run(client, steps)
    client.resolve_case.assert_not_awaited()
    assert client.apply_override.await_count == 1


@pytest.mark.asyncio
async def test_refusal_toast_names_core_reason():
    """Core's 400 decision_id_mismatch (nthlayer-core server.py
    post_verdict_override) reaches the operator's toast, unrendered."""
    client = _client(_proposal_rows(), override=[APIResult(
        ok=False, status_code=400, error="decision_id_mismatch",
        detail={"path": "vrd-1", "body": "vrd-2"})])
    toasts: list[tuple[str, dict]] = []

    async def steps(app, screen, pilot):
        app.notify = lambda message, **kwargs: toasts.append((message, kwargs))
        await _confirm(pilot, "")
        assert screen.last_reject_outcome is RejectOutcome.REFUSED

    await _run(client, steps)
    ((message, kwargs),) = toasts
    assert message.endswith("Core said: decision_id_mismatch: path=vrd-1, body=vrd-2")
    assert kwargs == {"severity": "error", "markup": False}
    client.resolve_case.assert_not_awaited()


@pytest.mark.asyncio
async def test_half_done_reject_is_finished_without_a_dialog():
    """The Bench's override landed but the case was not resolved, and the
    screen that held the retry is gone: a fresh screen resolves it."""
    rem = produced("remediation_proposed", 2)
    target = reject_target(CASE_ID, a_case(), chain(rem))
    body = build_reject_override(target, "no", now=T0 + timedelta(minutes=3))
    client = _client(chain(rem, override_child_for(rem["id"], body)))

    async def steps(app, screen, pilot):
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert app.screen is screen

    screen = await _run(client, steps)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    client.apply_override.assert_not_awaited()
    client.resolve_case.assert_awaited_once_with(CASE_ID, f"override-{rem['id']}")


@pytest.mark.asyncio
async def test_slow_core_does_not_hold_the_keys():
    """x on a core that answers only after 2s: escape is handled first.

    A handler that awaited core inline would hold the x press, and so the
    escape behind it, until core answered.
    """
    client = _client(_proposal_rows())
    answered = []

    async def slow_get_case(case_id):
        await asyncio.sleep(2)
        answered.append(case_id)
        return APIResult(ok=True, status_code=200, data=a_case())

    async def steps(app, screen, pilot):
        client.get_case.side_effect = slow_get_case
        await pilot.press("x")
        await pilot.press("escape")
        await pilot.pause()
        assert answered == []
        assert app.screen is not screen

    await _run(client, steps)
    client.apply_override.assert_not_awaited()


@pytest.mark.asyncio
async def test_stored_retry_is_dropped_once_the_case_is_closed():
    client = _client(_proposal_rows(),
                     override=[APIResult(ok=False, status_code=0, error="connection_failed")])

    async def steps(app, screen, pilot):
        await _confirm(pilot, "no")
        assert screen.last_reject_outcome is RejectOutcome.UNREACHABLE
        assert screen.has_pending_reject
        # Someone resolved the case meanwhile.
        client.get_case.return_value = APIResult(ok=True, status_code=200, data=a_case("resolved"))
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert app.screen is screen
        assert not screen.has_pending_reject

    await _run(client, steps)
    assert client.apply_override.await_count == 1
    client.resolve_case.assert_not_awaited()


@pytest.mark.asyncio
async def test_leaving_the_screen_does_not_cut_a_reject_off():
    """Confirm, core slow on the override, escape: the writes still finish."""
    rows = _proposal_rows()
    rem = rows[-1]
    client = _client(rows)
    release = asyncio.Event()

    async def slow_override(verdict_id, body):
        await release.wait()
        return OK_OVERRIDE

    async def steps(app, screen, pilot):
        client.apply_override.side_effect = slow_override
        await _confirm(pilot, "no")
        await pilot.press("escape")
        await pilot.pause()
        assert app.screen is not screen
        release.set()
        for _ in range(5):
            await pilot.pause()
        client.resolve_case.assert_awaited_once_with(CASE_ID, f"override-{rem['id']}")

    screen = await _run(client, steps)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED


@pytest.mark.asyncio
async def test_reopened_case_cannot_start_a_second_reject():
    """Escape mid-write, reopen the case, x: no second dialog, one override."""
    client = _client(_proposal_rows())
    release = asyncio.Event()

    async def slow_override(verdict_id, body):
        await release.wait()
        return OK_OVERRIDE

    async def steps(app, screen, pilot):
        client.apply_override.side_effect = slow_override
        await _confirm(pilot, "no")
        await pilot.press("escape")
        await pilot.pause()
        reopened = CaseDetailScreen(client, CASE_ID)
        app.push_screen(reopened)
        await pilot.pause()
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert app.screen is reopened
        release.set()
        for _ in range(5):
            await pilot.pause()
        # Once the first reject has finished, the case is free again.
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)

    await _run(client, steps)
    assert client.apply_override.await_count == 1


@pytest.mark.asyncio
async def test_leaving_mid_read_frees_the_case():
    """Escape while the read is slow: the case can be rejected again."""
    client = _client(_proposal_rows())
    answer = asyncio.Event()
    original = client.get_case.return_value

    async def slow_get_case(case_id):
        await answer.wait()
        return original

    async def steps(app, screen, pilot):
        client.get_case.side_effect = slow_get_case
        await pilot.press("x")
        await pilot.press("escape")
        await pilot.pause()
        client.get_case.side_effect = None
        reopened = CaseDetailScreen(client, CASE_ID)
        app.push_screen(reopened)
        await pilot.pause()
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)
        answer.set()

    await _run(client, steps)


@pytest.mark.asyncio
async def test_screen_gone_before_the_read_starts_frees_the_case():
    """x, then the screen is removed before its read worker ever runs: the
    worker never reaches its finally, so on_unmount must release the case.
    The never-started worker is simulated by a run_worker that drops it."""
    client = _client(_proposal_rows())

    async def steps(app, screen, pilot):
        dropped = []
        screen.run_worker = lambda work, **kwargs: dropped.append(work.close())
        await pilot.press("x")
        await pilot.pause()
        assert len(dropped) == 1
        await pilot.press("escape")
        await pilot.pause()
        reopened = CaseDetailScreen(client, CASE_ID)
        app.push_screen(reopened)
        await pilot.pause()
        await pilot.press("x")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.screen, RejectProposalScreen)

    await _run(client, steps)


@pytest.mark.asyncio
@pytest.mark.parametrize(("operator", "reviewer"), [
    (None, "operator"),   # an app with no operator: the role label
    ("alice", "alice"),
    ("", "operator"),
])
async def test_the_override_names_the_operator_as_reviewer(operator, reviewer):
    """opensrm-4ohq: the reject override's reviewer is the app's operator."""
    client = _client(_proposal_rows())

    async def steps(app, screen, pilot):
        await _confirm(pilot, "no")

    screen = await _run(client, steps, operator=operator)
    assert screen.last_reject_outcome is RejectOutcome.CLOSED
    (_, body), _ = client.apply_override.await_args
    assert body["reviewer"] == reviewer
