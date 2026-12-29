"""Tests for ``nthlayer_bench.widgets.case_brief.CaseBriefPanel``.

Uses Textual's ``App.run_test()`` harness. The widget calls into
``build_paging_brief`` which is patched to return canned ``PagingBrief``
or raise ``BriefError`` subclasses. We assert on rendered widget content
per ``BriefState`` and on inline error rendering — not on visual layout.
"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from case_fixtures import Core
from nthlayer_common.api_client import APIResult
from textual.app import App, ComposeResult
from textual.widgets import Static

from nthlayer_bench.sre.brief import (
    AnchorVerdictMissingError,
    CaseNotFoundError,
    CoreUnreachableError,
    PagingBrief,
    build_paging_brief,
)
from nthlayer_bench.widgets.case_brief import CaseBriefPanel


class _Harness(App):
    """Minimal Textual app that mounts a single CaseBriefPanel for tests."""

    def __init__(self, panel: CaseBriefPanel) -> None:
        super().__init__()
        self._panel = panel

    def compose(self) -> ComposeResult:
        yield self._panel


_WIDGET_IDS = ("header", "status", "summary", "cause", "blast", "recommended", "context", "error")


async def _run_panel(
    *,
    return_value: PagingBrief | None = None,
    side_effect: Exception | None = None,
) -> dict[str, str]:
    """Mount the panel, patch ``build_paging_brief`` with the given mock
    behaviour, run until the first refresh completes, and return each
    widget's rendered text."""
    panel = CaseBriefPanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    mock = AsyncMock(return_value=return_value, side_effect=side_effect)
    with patch("nthlayer_bench.widgets.case_brief.build_paging_brief", new=mock):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()  # let call_later fire and refresh complete
            return {
                wid: str(panel.query_one(f"#{wid}", Static).content)
                for wid in _WIDGET_IDS
            }


async def _run_with_brief(brief: PagingBrief) -> dict[str, str]:
    return await _run_panel(return_value=brief)


async def _run_with_exception(exc: Exception) -> dict[str, str]:
    return await _run_panel(side_effect=exc)


# ------------------------------------------------------------------ #
# State-aware rendering                                                #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_minimal_state_with_anchor_summary():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=None,
        summary="anchor reasoning",
        state="minimal",
        awaiting=["triage", "investigation", "remediation"],
    )
    text = await _run_with_brief(brief)
    assert "Severity: unknown" in text["header"]
    assert "minimal" in text["status"]
    assert "anchor reasoning" in text["summary"]
    # Cause placeholder shown for minimal state.
    assert "Awaiting triage" in text["cause"]


@pytest.mark.asyncio
async def test_widget_renders_triage_complete_state():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=2,
        summary="SEV-2 triage",
        blast_radius=["fraud-detect"],
        state="triage_complete",
        awaiting=["investigation", "remediation"],
    )
    text = await _run_with_brief(brief)
    assert "P2" in text["header"]
    assert "triage_complete" in text["status"]
    assert "Investigation in progress" in text["cause"]
    assert "fraud-detect" in text["blast"]


@pytest.mark.asyncio
async def test_widget_renders_investigation_complete_state():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=1,
        summary="SEV-1 triage",
        likely_cause="bad deploy",
        cause_confidence=0.74,
        state="investigation_complete",
        awaiting=["remediation"],
    )
    text = await _run_with_brief(brief)
    assert "investigation_complete" in text["status"]
    assert "bad deploy" in text["cause"]
    # Awaiting-remediation placeholder shown until remediation arrives.
    assert "awaiting remediation" in text["recommended"].lower()


@pytest.mark.asyncio
async def test_widget_renders_remediation_proposed_state_with_target():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=1,
        summary="SEV-1",
        likely_cause="bad deploy",
        cause_confidence=0.74,
        recommended_action="rollback",
        recommended_target="fraud-detect",
        state="remediation_proposed",
    )
    text = await _run_with_brief(brief)
    assert "P1" in text["header"]
    # remediation_proposed clears the status line.
    assert text["status"] == ""
    assert "rollback on fraud-detect" in text["recommended"]


@pytest.mark.asyncio
async def test_widget_renders_degraded_remediation_as_manual_intervention():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=2,
        summary="SEV-2",
        likely_cause="cause",
        cause_confidence=0.5,
        recommended_action=None,
        recommended_target=None,
        state="remediation_proposed",
    )
    text = await _run_with_brief(brief)
    assert "manual intervention required" in text["recommended"]


@pytest.mark.asyncio
async def test_widget_renders_what_became_of_an_approved_action():
    text = await _run_with_brief(PagingBrief(
        case_id="case-123", service="fraud-detect", severity=2, summary="SEV-2",
        approval_result="executed: rollback on fraud-detect", state="remediation_proposed"))
    assert text["recommended"] == "Approval result: executed: rollback on fraud-detect"


@pytest.mark.asyncio
@pytest.mark.parametrize("state", ["triage_complete", "investigation_complete", "remediation_proposed"])
async def test_widget_tells_the_operator_to_take_over_when_no_agent_is_to_come(state):
    text = await _run_with_brief(PagingBrief(
        case_id="case-123", service="fraud-detect", severity=2, summary="SEV-2", state=state))
    assert text["status"] == ("" if state == "remediation_proposed" else f"Status: {state}")
    assert text["cause"] == "Likely cause: not known"
    assert text["recommended"] == "Recommended: manual intervention required"


@pytest.mark.parametrize("state, awaiting, status", [
    ("triage_complete", ["investigation"], "Status: communication failed (awaiting: investigation)"),
    ("investigation_complete", [], "Status: communication failed"),
    ("remediation_proposed", [], "Status: communication failed"),
])
async def test_widget_says_which_agent_failed(state, awaiting, status):
    text = await _run_with_brief(PagingBrief(
        case_id="case-123", service="fraud-detect", severity=2, summary="SEV-2",
        state=state, awaiting=awaiting, failed=["communication"]))
    assert text["status"] == status


async def test_a_failed_agent_is_not_muted_and_the_warning_goes_when_it_does():
    def brief(*failed: str) -> PagingBrief:
        return PagingBrief(case_id="case-123", service="fraud-detect", severity=2,
                           summary="SEV-2", state="triage_complete", failed=list(failed))

    class Harness(_Harness):
        CSS = "#muted { color: $text-muted; } #warning { color: $text-warning; }"

        def compose(self) -> ComposeResult:
            yield Static(id="muted")
            yield Static(id="warning")
            yield self._panel

    panel = CaseBriefPanel(AsyncMock(), "case-123")
    with patch("nthlayer_bench.widgets.case_brief.build_paging_brief",
               AsyncMock(return_value=brief())):
        async with Harness(panel).run_test() as pilot:
            muted, warning = (pilot.app.query_one(f"#{name}").styles.color
                              for name in ("muted", "warning"))
            assert muted != warning
            for failed, color in (((), muted), (("investigation",), warning), ((), muted)):
                panel._render_brief(brief(*failed))
                await pilot.pause()
                assert panel.query_one("#status").styles.color == color


@pytest.mark.asyncio
async def test_widget_awaits_an_investigation_that_no_proposal_will_follow():
    text = await _run_with_brief(PagingBrief(
        case_id="case-123", service="fraud-detect", severity=2, summary="SEV-2",
        state="triage_complete", awaiting=["investigation"]))
    assert text["cause"] == "Likely cause: Investigation in progress"
    assert text["recommended"] == "Recommended: manual intervention required"


@pytest.mark.asyncio
async def test_widget_still_waits_for_the_remediation_after_an_investigation_with_no_cause():
    text = await _run_with_brief(PagingBrief(
        case_id="case-123", service="fraud-detect", severity=2, summary="SEV-2",
        state="investigation_complete", awaiting=["remediation"]))
    assert text["cause"] == "Likely cause: not known"
    assert "awaiting remediation" in text["recommended"].lower()


@pytest.mark.asyncio
async def test_widget_renders_recommended_action_without_target():
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=2,
        summary="SEV-2",
        recommended_action="rollback",
        recommended_target=None,
        state="remediation_proposed",
    )
    text = await _run_with_brief(brief)
    assert text["recommended"] == "Recommended: rollback"


# ------------------------------------------------------------------ #
# Inline error states                                                  #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_case_not_found():
    text = await _run_with_exception(CaseNotFoundError("case-missing"))
    assert "not found" in text["error"]
    # Positive-state fields cleared so stale data doesn't mislead.
    assert text["header"] == ""
    assert text["summary"] == ""


@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_anchor_missing():
    text = await _run_with_exception(AnchorVerdictMissingError("vrd-missing"))
    assert "Data integrity" in text["error"] or "anchor" in text["error"].lower()


@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_core_unreachable():
    text = await _run_with_exception(CoreUnreachableError({"detail": "x"}))
    assert "unreachable" in text["error"].lower()


# ------------------------------------------------------------------ #
# Refresh interval                                                     #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_polls_at_configured_interval():
    """Acceptance criterion: panel refreshes every 5s. Verify the interval
    setting (we don't fast-forward 5s of wall-clock — the assertion is on
    the constant, not a timing race)."""
    from nthlayer_bench.widgets.polling import REFRESH_SECONDS

    assert REFRESH_SECONDS == 5.0


@pytest.mark.asyncio
async def test_widget_does_not_parse_rich_markup_in_verdict_strings():
    """Verdict text (judgment.reasoning, metadata.custom values) flows
    from LLM agents. A summary containing `[bold]` or unbalanced brackets
    must NOT be parsed as Rich markup — it should render literally.
    Pins the ``markup=False`` flag on the data-bearing Static widgets."""
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=2,
        summary="error: [unexpected] bracket and [bold red]markup[/]",
        likely_cause="cause with [italic]formatting[/italic]",
        cause_confidence=0.5,
        recommended_action="rollback",
        recommended_target="[malicious] target",
        state="remediation_proposed",
    )
    text = await _run_with_brief(brief)

    # Text renders verbatim, no markup expansion or parse failure.
    assert "[unexpected]" in text["summary"]
    assert "[bold red]markup[/]" in text["summary"]
    assert "[italic]" in text["cause"]
    assert "[malicious] target" in text["recommended"]


# ------------------------------------------------------------------ #
# Reentrant refresh + unmount lifecycle                                #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_skips_reentrant_refresh_when_previous_in_flight():
    """If a previous _refresh is still in flight (slow core, large
    descendant chain), a second invocation must not race the first — the
    lock skips the tick. Tested at the lock-semantics level directly,
    without mounting in a Textual app, since the invariant being asserted
    is about ``self._refresh_lock``, not rendering."""
    panel = CaseBriefPanel(AsyncMock(), "case-123")
    gate = asyncio.Event()
    call_count = {"n": 0}

    async def slow_do_refresh():
        call_count["n"] += 1
        await gate.wait()

    panel._do_refresh = slow_do_refresh  # type: ignore[method-assign]

    first = asyncio.create_task(panel._refresh())
    # Yield once so first acquires the lock and parks on gate.
    await asyncio.sleep(0)

    # Second invocation must see the lock held and bail without calling _do_refresh.
    await panel._refresh()
    assert call_count["n"] == 1, "Second refresh must not invoke _do_refresh"

    gate.set()
    await first
    assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_widget_unmount_stops_refresh_timer():
    """Spec line 201: when the user navigates away from the case, the
    widget's on_unmount must clear the interval. Capture the timer so the
    test can observe its stopped state."""
    panel = CaseBriefPanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    brief = PagingBrief(
        case_id="case-123",
        service="fraud-detect",
        severity=2,
        summary="s",
        state="triage_complete",
        awaiting=["investigation", "remediation"],
    )
    with patch(
        "nthlayer_bench.widgets.case_brief.build_paging_brief",
        new=AsyncMock(return_value=brief),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            assert panel._timer is not None
            timer = panel._timer
            await panel.remove()
            await pilot.pause()
            # Public-API assertion: on_unmount cleared the panel's timer
            # reference. The Textual-private attributes (timer._active,
            # timer._task) intentionally aren't asserted on; they would
            # break on Textual minor bumps without telling us anything
            # the public reference doesn't already cover.
            assert panel._timer is None
            del timer  # silence unused-variable hints; captured for future debugging only


# ------------------------------------------------------------------ #
# The context block (opensrm-tko8.6)                                   #
# ------------------------------------------------------------------ #

def _text(panel: CaseBriefPanel, widget_id: str = "context") -> str:
    return str(panel.query_one(f"#{widget_id}", Static).content)


async def _refresh(panel: CaseBriefPanel) -> None:
    """A refresh, and the context read it may have started."""
    await panel._refresh()
    await panel.workers.wait_for_complete()


def _panel(core: Core, case: int = 0) -> CaseBriefPanel:
    return CaseBriefPanel(core.client, core.cases[case]["id"])


@pytest.mark.parametrize("scenario", ["ordinary", "infrastructure"])
async def test_the_context_is_shown_and_its_snapshot_read_once(scenario):
    core = Core(scenario)
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await pilot.pause()
        assert _text(panel).split("\n")[1].split() == [
            "Runbook", "https://runbooks.example.com/payment-api", "(manifest:", "ownership.runbook)"]
        shown = _text(panel)
        await _refresh(panel)
        await _refresh(panel)
        assert _text(panel) == shown
        assert core.client.get_assessments.await_count == 1
        assert core.client.get_descendants.await_count >= 3


async def test_a_case_that_names_only_its_own_breach_looks_for_no_snapshot():
    """respond's fallback opened it, before correlate wrote a snapshot."""
    core = Core("shared_breach")
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        assert _text(panel, "status") == "" and _text(panel, "recommended").endswith("rollback on payment-api")
        assert _text(panel) == ""
        assert core.client.get_assessments.await_count == 0


async def test_a_case_with_no_respond_verdict_yet_reads_no_snapshot_until_it_has_one():
    core = Core("ordinary")
    core.verdicts, later = core.verdicts[:1], core.verdicts
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        assert _text(panel) == ""
        assert core.client.get_assessments.await_count == 0
        core.verdicts = later
        await _refresh(panel)
        assert _text(panel).startswith("Context")


@pytest.mark.parametrize("change", ["no snapshot", "no context"])
async def test_a_case_without_context_shows_no_block_and_no_error(change):
    core = Core("ordinary")
    if change == "no snapshot":
        core.assessments = []
    else:
        core.assessments[0]["data"]["context"] = []
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        await _refresh(panel)
        assert (_text(panel), _text(panel, "error")) == ("", "")
        assert core.client.get_assessments.await_count == 1


@pytest.mark.parametrize("failure", [
    {"side_effect": httpx.ReadError("dropped")},
    {"return_value": APIResult(ok=False, status_code=503, error="dropped")},
])
async def test_a_context_that_cannot_be_read_says_so_and_leaves_the_brief(failure, caplog):
    core = Core("ordinary")
    works = core.client.get_assessments
    core.client.get_assessments = AsyncMock(**failure)
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        await _refresh(panel)
        assert "dropped" in _text(panel)
        assert _text(panel, "error") == ""
        assert _text(panel, "recommended") == "Recommended: rollback on payment-api"
        assert len([r for r in caplog.records if r.exc_info]) == 1  # not once a refresh
        core.client.get_assessments = works
        await _refresh(panel)
        assert "Runbook" in _text(panel)


async def test_the_context_goes_and_comes_back_with_the_brief():
    core = Core("ordinary")
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        reads = core.client.get_verdict.side_effect
        core.client.get_verdict.side_effect = httpx.ReadError("dropped")
        await _refresh(panel)
        assert "dropped" in _text(panel, "error")
        assert _text(panel) == ""
        core.client.get_verdict.side_effect = reads
        await _refresh(panel)
        assert "Runbook" in _text(panel)
        assert core.client.get_assessments.await_count == 1


async def test_a_slow_context_read_does_not_hold_up_the_brief():
    core = Core("ordinary")
    core.verdicts, later = core.verdicts[:2], core.verdicts
    answer, read = asyncio.Event(), core.client.get_assessments.side_effect

    async def slow(**query):
        await answer.wait()
        return await read(**query)

    core.client.get_assessments.side_effect = slow
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        assert "triage_complete" in _text(panel, "status")
        core.verdicts = later
        await panel._refresh()
        assert _text(panel, "recommended") == "Recommended: rollback on payment-api"
        assert _text(panel) == ""
        await pilot.pause()
        assert core.client.get_assessments.await_count == 1  # one read at a time
        answer.set()
        await panel.workers.wait_for_complete()
        assert "Runbook" in _text(panel)


async def test_a_context_read_that_ends_under_an_error_is_shown_with_the_next_brief():
    core = Core("ordinary")
    answer, read = asyncio.Event(), core.client.get_assessments.side_effect

    async def slow(**query):
        await answer.wait()
        return await read(**query)

    core.client.get_assessments.side_effect = slow
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        reads = core.client.get_verdict.side_effect
        core.client.get_verdict.side_effect = httpx.ReadError("dropped")
        await panel._refresh()
        answer.set()
        await panel.workers.wait_for_complete()
        assert "dropped" in _text(panel, "error")
        assert _text(panel) == ""
        core.client.get_verdict.side_effect = reads
        await panel._refresh()
        assert "Runbook" in _text(panel)


async def test_a_context_read_that_ends_when_the_panel_is_gone_is_dropped():
    core = Core("ordinary")
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await panel._refresh()
        await panel.workers.wait_for_complete()
        await panel.remove()
        await panel._read_context(await build_paging_brief(core.client, core.cases[0]["id"]))


async def test_text_from_a_manifest_is_shown_as_text():
    core = Core("ordinary")
    core.assessments[0]["data"]["context"][0].update(ref="[/red]\x1b[2J", title="[bold]")
    panel = _panel(core)
    async with _Harness(panel).run_test() as pilot:
        await pilot.pause()
        await _refresh(panel)
        assert _text(panel).split("\n")[1].startswith("  [bold]  [/red]\\x1b[2J")


async def test_a_long_context_can_be_scrolled_to_its_end():
    core = Core("ordinary")
    core.assessments[0]["data"]["context"][2]["ref"] = "sum(x) + " * 400
    panel = _panel(core)
    async with _Harness(panel).run_test(size=(80, 24)) as pilot:
        await pilot.pause()
        await _refresh(panel)
        await pilot.pause()
        assert panel.max_scroll_y > 0
        panel.focus()
        await pilot.press("end")
        await pilot.pause()
        await pilot.wait_for_animation()
        assert panel.scroll_y == panel.max_scroll_y
