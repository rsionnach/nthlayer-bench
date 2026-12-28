"""Tests for the Bench Textual application."""

import contextlib
import hashlib

import httpx
import pytest
from nthlayer_common.api_client import APIResult
from textual.screen import Screen
from textual.widgets import Header
from unittest.mock import AsyncMock, MagicMock, patch

from core_auth import WHOAMI

from nthlayer_bench.app import (
    OPERATOR_CHECK_SECONDS,
    BenchApp,
    ConnectionState,
    ConnectionStatus,
    RECONNECT_BASE_INTERVAL,
    RECONNECT_MAX_INTERVAL,
    _compute_next_interval,
)
from nthlayer_bench.sre import OperatorCheck, OperatorIdentity, check_operator
from nthlayer_bench.sre.brief import CoreUnreachableError
from nthlayer_bench.sre.case_bench import CaseBenchView
from nthlayer_bench.sre.escalation import EscalationMonitor

REAL_POLL = EscalationMonitor.poll  # conftest.py stubs it for every test but the monitor's own


@contextlib.contextmanager
def _empty_case_bench():
    """Patch fetch_case_bench to return an empty view so app-lifecycle
    tests don't crash on the case-bench panel's auto-poll.

    BenchApp pushes CaseBenchScreen on mount when no --case-id is set;
    that screen mounts CaseBenchPanel which calls fetch_case_bench on
    its first refresh. Tests that aren't exercising the case-bench
    code path inject an empty result here so the panel renders
    'No active cases.' and stays out of the way."""
    with patch(
        "nthlayer_bench.widgets.case_bench.fetch_case_bench",
        new=AsyncMock(return_value=CaseBenchView()),
    ):
        yield


class TestConnectionStatus:
    def test_initial_state_disconnected(self):
        cs = ConnectionStatus("http://localhost:8000")
        assert not cs.is_connected

    async def test_connected_on_healthy_core(self):
        cs = ConnectionStatus("http://test:8000")

        mock_response = AsyncMock()
        mock_response.status_code = 200

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()

        assert cs.is_connected

    async def test_degraded_on_non_200_response(self):
        cs = ConnectionStatus("http://test:8000")

        mock_response = AsyncMock()
        mock_response.status_code = 503

        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()

        assert not cs.is_connected

    async def test_disconnected_on_connection_error(self):
        cs = ConnectionStatus("http://test:8000")

        import httpx
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()

        assert not cs.is_connected


class TestReconnectBackoff:
    """Bead 9a: exponential backoff schedule for ConnectionStatus
    health checks. Tests at the pure-helper level so the full sequence
    can be asserted without driving Textual on real wall-clock waits."""

    def test_no_failures_returns_base_interval(self):
        assert _compute_next_interval(0) == RECONNECT_BASE_INTERVAL

    def test_negative_failures_returns_base_interval(self):
        """Defensive: a negative count (shouldn't happen but defensive)
        falls back to BASE rather than crashing on a negative power."""
        assert _compute_next_interval(-1) == RECONNECT_BASE_INTERVAL

    def test_one_failure_doubles_to_ten(self):
        assert _compute_next_interval(1) == 10.0

    def test_two_failures_doubles_to_twenty(self):
        assert _compute_next_interval(2) == 20.0

    def test_three_failures_doubles_to_forty(self):
        assert _compute_next_interval(3) == 40.0

    def test_four_failures_caps_at_max(self):
        """5 * 2^4 = 80 → clamped to MAX (60)."""
        assert _compute_next_interval(4) == RECONNECT_MAX_INTERVAL

    def test_high_failure_count_stays_capped(self):
        """Long core outage (10 consecutive failures) doesn't blow up
        the interval into hours — caps cleanly at MAX."""
        assert _compute_next_interval(10) == RECONNECT_MAX_INTERVAL

    def test_an_outage_of_days_stays_capped(self):
        """5.0 * 2 ** 1024 raises OverflowError, which ended the app."""
        assert _compute_next_interval(1024) == RECONNECT_MAX_INTERVAL
        assert _compute_next_interval(100_000) == RECONNECT_MAX_INTERVAL


class TestConnectionStatusBackoffState:
    """Integration of the backoff into ConnectionStatus state."""

    async def test_consecutive_failures_increment_on_connection_error(self):
        cs = ConnectionStatus("http://test:8000")
        assert cs._consecutive_failures == 0

        import httpx
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()
                await cs._check_health()
                await cs._check_health()

        assert cs._consecutive_failures == 3

    async def test_successful_health_check_resets_failures_to_zero(self):
        cs = ConnectionStatus("http://test:8000")
        cs._consecutive_failures = 5  # simulate prior outage

        mock_response = AsyncMock()
        mock_response.status_code = 200
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()

        assert cs._consecutive_failures == 0
        assert cs.is_connected

    async def test_degraded_response_resets_failures(self):
        """Non-200 (e.g. 503) means core is reachable but degraded —
        not a network failure. Reset the backoff so we keep polling
        at BASE cadence and surface recovery quickly."""
        cs = ConnectionStatus("http://test:8000")
        cs._consecutive_failures = 3

        mock_response = AsyncMock()
        mock_response.status_code = 503
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(return_value=mock_response)

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer"):
                await cs._check_health()

        assert cs._consecutive_failures == 0
        assert not cs.is_connected  # 503 → not connected, but failures reset

    async def test_check_schedules_next_with_backed_off_interval(self):
        """End-to-end: a connection error increments failures and the
        next check is scheduled at the backed-off interval, not BASE."""
        cs = ConnectionStatus("http://test:8000")

        import httpx
        mock_client = AsyncMock()
        mock_client.__aenter__ = AsyncMock(return_value=mock_client)
        mock_client.__aexit__ = AsyncMock(return_value=False)
        mock_client.get = AsyncMock(side_effect=httpx.ConnectError("refused"))

        with patch("nthlayer_bench.app.httpx.AsyncClient", return_value=mock_client):
            with patch.object(cs, "set_timer") as set_timer:
                # First failure → consecutive_failures=1 → next interval=10s
                await cs._check_health()
                set_timer.assert_called_with(10.0, cs._check_health)

                # Second failure → 20s
                await cs._check_health()
                set_timer.assert_called_with(20.0, cs._check_health)

                # Third → 40s
                await cs._check_health()
                set_timer.assert_called_with(40.0, cs._check_health)


def _health(result) -> AsyncMock:
    """An httpx client whose GET /health answers *result*: a status code, or
    an exception to raise."""
    client = AsyncMock()
    client.__aenter__ = AsyncMock(return_value=client)
    client.__aexit__ = AsyncMock(return_value=False)
    if isinstance(result, Exception):
        client.get = AsyncMock(side_effect=result)
    else:
        client.get = AsyncMock(return_value=AsyncMock(status_code=result))
    return client


def _refuse():
    raise httpx.ConnectError("refused")


class TestConnectionInHeader:
    """opensrm-8545: the operator sees the connection state on every screen."""

    @pytest.mark.parametrize(
        ("result", "state"),
        [
            (200, ConnectionState.CONNECTED),
            (503, ConnectionState.DEGRADED),
            (httpx.ConnectError("refused"), ConnectionState.DISCONNECTED),
        ],
    )
    async def test_every_screen_header_shows_the_state_and_the_operator(self, result, state):
        from nthlayer_bench.screens.case_detail import CaseDetailScreen
        from nthlayer_bench.screens.case_review import CaseReviewScreen
        from nthlayer_bench.screens.situation_board import SituationBoardScreen

        app = BenchApp(core_url="http://test:8000", identity=OperatorIdentity("alice", "alice"))
        expected = f"{state.value} · operator: alice"
        # What the panels show does not matter here: core is down for them.
        down = AsyncMock(side_effect=CoreUnreachableError({}))
        with (
            _empty_case_bench(),
            patch("nthlayer_bench.app.httpx.AsyncClient", return_value=_health(result)),
            patch("nthlayer_bench.widgets.case_brief.build_paging_brief", down),
            patch("nthlayer_bench.widgets.case_review.build_post_incident_review", down),
            patch("nthlayer_bench.widgets.situation_board.fetch_situation_board", down),
        ):
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app.screen.query_one(Header).screen_sub_title == expected
                for screen in (
                    SituationBoardScreen(AsyncMock()),
                    CaseDetailScreen(AsyncMock(), "c-1"),
                    CaseReviewScreen(AsyncMock(), "c-1"),
                ):
                    await app.push_screen(screen)
                    assert app.screen is screen
                    assert screen.query_one(Header).screen_sub_title == expected

    async def test_the_header_follows_a_change_of_state(self):
        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench(), patch("nthlayer_bench.app.httpx.AsyncClient") as client:
            client.return_value = _health(200)
            async with app.run_test() as pilot:
                await pilot.pause()
                status = app.screen_stack[0].query_one(ConnectionStatus)
                assert app.sub_title.startswith(ConnectionState.CONNECTED.value)
                client.return_value = _health(httpx.ConnectError("refused"))
                await status._check_health()
                await pilot.pause()
                assert app.sub_title.startswith(ConnectionState.DISCONNECTED.value)
                client.return_value = _health(200)
                await status._check_health()
                await pilot.pause()
                assert app.sub_title.startswith(ConnectionState.CONNECTED.value)

    def test_the_states_differ_in_what_a_narrow_header_still_shows(self):
        """At 40 columns the title leaves room for four characters."""
        assert len({state.value[:4] for state in ConnectionState}) == len(ConnectionState)

    @pytest.mark.parametrize("answer, state, checks", [
        (APIResult(ok=True, status_code=200, data=[]), ConnectionState.CONNECTED, 1),
        # an error is an answer too
        (APIResult(ok=False, status_code=500, error="internal"), ConnectionState.CONNECTED, 1),
        (APIResult(ok=False, status_code=0, error="connection_failed"), ConnectionState.DISCONNECTED, 0),
    ])
    async def test_an_answer_to_the_breach_poll_ends_the_wait_for_the_next_health_check(
            self, monkeypatch, answer, state, checks):
        """The backoff reaches 60 s; the poll runs every 5, whatever screen is open."""
        monkeypatch.setattr(EscalationMonitor, "poll", REAL_POLL)
        app = BenchApp(core_url="http://test:8000")
        app._client = AsyncMock()
        app._client.get_verdicts.return_value = APIResult(ok=False, status_code=0, error="connection_failed")
        with _empty_case_bench(), patch("nthlayer_bench.app.httpx.AsyncClient") as client:
            client.return_value = _health(httpx.ConnectError("refused"))
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app._connection.state is ConnectionState.DISCONNECTED
                client.return_value = healthy = _health(200)
                app._client.get_verdicts.return_value = answer
                await app.push_screen(Screen())
                await app._poll_escalations()
                await pilot.pause()
                assert app._connection.state is state
                # Once connected, a further answer asks for no extra check.
                await app._poll_escalations()
                await pilot.pause()
                assert healthy.get.await_count == checks

    async def test_a_check_in_flight_is_not_doubled(self):
        """Each check starts the timer for the next: two would poll twice."""
        status = ConnectionStatus("http://test:8000")
        status.set_reactive(ConnectionStatus.state, ConnectionState.DISCONNECTED)
        with patch.object(status, "call_later") as call_later:
            status.check_now()
            call_later.assert_not_called()
            status._timer = timer = MagicMock()
            status.check_now()
            status.check_now()
            timer.stop.assert_called_once()
            call_later.assert_called_once_with(status._check_health)

            # The timer of a check that is now running has already fired.
            status._timer = MagicMock()
            call_later.reset_mock()
            client = _health(httpx.ConnectError("refused"))
            client.get.side_effect = lambda _url: status.check_now() or _refuse()
            with (
                patch("nthlayer_bench.app.httpx.AsyncClient", return_value=client),
                patch.object(status, "set_timer"),
            ):
                await status._check_health()
            client.get.assert_awaited_once()
            call_later.assert_not_called()

    async def test_trouble_stands_out_in_the_header(self):
        """Not by its words alone: an operator watches the queue, not the title."""
        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench(), patch.object(ConnectionStatus, "_check_health", AsyncMock()):
            async with app.run_test() as pilot:
                await pilot.pause()
                status = app.screen_stack[0].query_one(ConnectionStatus)
                title = app.screen.query_one("HeaderTitle")
                colors = {}
                for state in (*ConnectionState, ConnectionState.CONNECTED):
                    status.state = state
                    await pilot.pause()
                    colors[state] = title.styles.color
                calm = colors[ConnectionState.CONNECTED]
                assert colors[ConnectionState.CHECKING] == calm
                assert colors[ConnectionState.DEGRADED] != calm
                assert colors[ConnectionState.DISCONNECTED] != calm
                assert colors[ConnectionState.DEGRADED] != colors[ConnectionState.DISCONNECTED]

    def test_the_connection_state_is_not_dimmed(self):
        app = BenchApp(core_url="http://test:8000")
        # Plain text: an operator name is never parsed as markup either.
        content = app.format_title("title", "[red]state")
        assert content.plain == "title — [red]state"
        assert content.spans == []

    async def test_before_the_first_answer_the_header_claims_neither(self):
        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench(), patch.object(ConnectionStatus, "_check_health", AsyncMock()):
            async with app.run_test() as pilot:
                await pilot.pause()
                assert app.sub_title.startswith(ConnectionState.CHECKING.value)


class TestBenchApp:
    def test_app_creates(self):
        app = BenchApp(core_url="http://test:8000")
        assert app.core_url == "http://test:8000"
        assert app.TITLE == "NthLayer Bench"

    def test_app_creates_with_no_initial_case_id(self):
        """Default behavior: launching the bench without --case-id leaves
        the app on its default screen (no auto-push). Backward compatible
        with the bench skeleton (opensrm-81rn.1)."""
        app = BenchApp(core_url="http://test:8000")
        assert app._initial_case_id is None

    def test_operator_defaults_to_the_role_label(self):
        """opensrm-4ohq: with no --operator the app records the role label."""
        app = BenchApp(core_url="http://test:8000")
        assert (app.identity.recorded, app.sub_title) == ("operator", "operator: operator")

    def test_a_hashed_operator_is_recorded_as_the_hash_and_shown_by_name(self):
        """opensrm-mww9: core gets the hash; the header, local only, shows
        the name and says it is hashed."""
        identity = OperatorIdentity("alice", hashlib.sha256(b"alice").hexdigest())
        app = BenchApp(core_url="http://test:8000", identity=identity)
        assert (app.identity, app.named_operator, app.sub_title) == (
            identity, identity, "operator: alice (hashed)")

    def test_a_plaintext_operator_is_recorded_and_shown_as_given(self):
        app = BenchApp(core_url="http://test:8000", identity=OperatorIdentity("alice", "alice"))
        assert (app.identity.recorded, app.sub_title) == ("alice", "operator: alice")

    def test_app_stores_initial_case_id(self):
        """--case-id passes through to the app constructor and is held
        for on_mount to push the case-detail screen."""
        app = BenchApp(core_url="http://test:8000", initial_case_id="case-XYZ")
        assert app._initial_case_id == "case-XYZ"

    async def test_app_closes_client_on_exit(self):
        """Resource cleanup: the shared CoreAPIClient must be closed on app
        shutdown so the underlying httpx connection pool isn't leaked
        across operator sessions."""
        from nthlayer_common.api_client import CoreAPIClient

        app = BenchApp(core_url="http://test:8000")

        with _empty_case_bench():
            async with app.run_test():
                # Touch the property so the lazy client gets instantiated.
                client = app.client
                assert isinstance(client, CoreAPIClient)
                assert app._client is client

                with patch.object(client, "close", new=AsyncMock()) as close_mock:
                    await app._on_exit_app()
                    close_mock.assert_awaited_once()

                # Closed client is cleared so a re-entered loop wouldn't
                # touch a stale connection pool.
                assert app._client is None

    async def test_app_exit_app_chains_super_even_when_close_raises(self):
        """If client.close() raises (transport half-closed by a server
        hang-up), Textual's super()._on_exit_app must still run so the
        message-loop teardown isn't stranded. The client is also cleared
        so the next exit attempt sees None."""
        from nthlayer_common.api_client import CoreAPIClient

        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench():
            async with app.run_test():
                client = app.client
                assert isinstance(client, CoreAPIClient)

                with patch.object(
                    client, "close", new=AsyncMock(side_effect=RuntimeError("transport gone"))
                ):
                    with pytest.raises(RuntimeError, match="transport gone"):
                        # super()._on_exit_app() runs in the finally block, but
                        # the original close-raise still propagates after.
                        await app._on_exit_app()

                assert app._client is None  # cleared in the finally branch

    async def test_app_exit_does_not_crash_when_client_is_none(self):
        """If _client is None at exit time (manually cleared, never
        instantiated, or already closed), _on_exit_app must handle it
        gracefully — None-guard in the finally branch."""
        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench():
            async with app.run_test():
                # Force-clear so we can exercise the None branch even
                # though the case-bench panel touched the client at mount.
                app._client = None
                await app._on_exit_app()  # must not raise

    async def test_app_pushes_case_detail_screen_when_initial_case_id_set(self):
        """End-to-end --case-id behavior: on mount, the app pushes a
        CaseDetailScreen wired to the configured case_id (NOT the case
        bench)."""
        from nthlayer_bench.screens.case_detail import CaseDetailScreen
        from nthlayer_bench.sre.brief import PagingBrief

        brief = PagingBrief(
            case_id="case-XYZ",
            service="fraud-detect",
            severity=2,
            summary="s",
            state="triage_complete",
            awaiting=["investigation", "remediation"],
        )
        app = BenchApp(core_url="http://test:8000", initial_case_id="case-XYZ")
        with patch(
            "nthlayer_bench.widgets.case_brief.build_paging_brief",
            new=AsyncMock(return_value=brief),
        ):
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                assert isinstance(app.screen, CaseDetailScreen)
                assert app.screen._case_id == "case-XYZ"

    async def test_app_pushes_case_bench_screen_when_no_initial_case_id(self):
        """Default behavior: bench launches without --case-id → operator
        lands on CaseBenchScreen (the queue) as the home view."""
        from nthlayer_bench.screens.case_bench import CaseBenchScreen

        app = BenchApp(core_url="http://test:8000")
        with _empty_case_bench():
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                assert isinstance(app.screen, CaseBenchScreen)

    async def test_app_dispatches_toast_on_new_escalation(self):
        """When EscalationMonitor.poll yields a new event, BenchApp's
        notify is called with severity-mapped Textual toast colour and
        markup-disabled message body."""
        from nthlayer_bench.sre.escalation import EscalationEvent

        app = BenchApp(core_url="http://test:8000")
        # Pre-mark baseline as done so the first poll's events fire.
        app._escalation_monitor._baseline_done = True

        events = [
            EscalationEvent(
                verdict_id="vrd-1",
                service="fraud-detect",
                severity="critical",
                summary="reversal rate at 8%",
                created_at="2026-04-30T10:25:00Z",
            )
        ]

        notify_calls = []

        def fake_notify(message, *, title=None, severity=None, markup=None, **kwargs):
            notify_calls.append({
                "message": message, "title": title,
                "severity": severity, "markup": markup,
            })

        with _empty_case_bench(), patch.object(
            app._escalation_monitor, "poll",
            new=AsyncMock(return_value=events),
        ):
            async with app.run_test() as pilot:
                with patch.object(app, "notify", side_effect=fake_notify):
                    await app._poll_escalations()
                await pilot.pause()

        assert len(notify_calls) == 1
        call = notify_calls[0]
        assert "reversal rate at 8%" in call["message"]
        assert "CRITICAL" in (call["title"] or "")
        assert "fraud-detect" in (call["title"] or "")
        assert call["severity"] == "error"  # critical → error (red)
        assert call["markup"] is False

    async def test_toast_message_includes_threshold_breaching_bounds(self):
        """opensrm-56ks: a threshold breach's toast body is
        escalation_message(event), summary plus breaching rows."""
        from nthlayer_bench.sre.escalation import EscalationEvent, escalation_message
        from nthlayer_bench.sre.thresholds import BreachingBound

        app = BenchApp(core_url="http://test:8000")
        app._escalation_monitor._baseline_done = True
        event = EscalationEvent(
            verdict_id="vrd-t", service="credit-decision", severity="high",
            summary="segments threshold breach on credit-decision",
            created_at="2026-12-12T10:00:00+00:00",
            breaching_bounds=[BreachingBound(bound="maximum_variance_from_overall",
                                             measured=0.08, limit=0.05, segment="smb")],
        )
        messages = []

        def fake_notify(message, **kwargs):
            messages.append(message)

        with _empty_case_bench(), patch.object(
            app._escalation_monitor, "poll", new=AsyncMock(return_value=[event]),
        ):
            async with app.run_test() as pilot:
                with patch.object(app, "notify", side_effect=fake_notify):
                    await app._poll_escalations()
                await pilot.pause()

        assert messages == [escalation_message(event)]
        assert len(messages[0].split("\n")) == 2

    async def test_app_dispatches_warning_severity_for_high_breaches(self):
        """High-severity breaches map to Textual's 'warning' (orange)
        rather than 'error' (red) so the operator can distinguish
        critical from high at a glance."""
        from nthlayer_bench.sre.escalation import EscalationEvent

        app = BenchApp(core_url="http://test:8000")
        app._escalation_monitor._baseline_done = True

        events = [
            EscalationEvent(
                verdict_id="vrd-2",
                service="fraud-detect",
                severity="high",
                summary="latency drift",
                created_at="2026-04-30T10:25:00Z",
            )
        ]

        notify_calls = []

        def fake_notify(message, *, title=None, severity=None, markup=None, **kwargs):
            notify_calls.append({"severity": severity, "title": title})

        with _empty_case_bench(), patch.object(
            app._escalation_monitor, "poll",
            new=AsyncMock(return_value=events),
        ):
            async with app.run_test() as pilot:
                with patch.object(app, "notify", side_effect=fake_notify):
                    await app._poll_escalations()
                await pilot.pause()

        assert notify_calls[0]["severity"] == "warning"
        assert "HIGH" in notify_calls[0]["title"]

    async def test_app_concurrent_polls_dispatch_toast_only_once(self):
        """Skip-if-locked guard: if the 5s tick fires while a previous
        poll is still in flight (slow core), the second invocation
        must not run — otherwise both would observe the same
        ``_seen_ids`` snapshot and dispatch the same toast twice.

        Tested at the lock-semantics level — exercises ``_poll_escalations``
        directly without mounting the full Textual app, since the
        invariant being asserted is about the BenchApp's own lock and
        notify dispatch, not about screen rendering."""
        import asyncio

        from nthlayer_bench.sre.escalation import EscalationEvent

        app = BenchApp(core_url="http://test:8000")
        app._escalation_monitor._baseline_done = True

        gate = asyncio.Event()
        call_count = {"polls": 0}

        async def slow_poll(client):
            call_count["polls"] += 1
            await gate.wait()
            return [
                EscalationEvent(
                    verdict_id="vrd-X",
                    service="fraud-detect",
                    severity="critical",
                    summary="x",
                    created_at="2026-04-30T10:00:00Z",
                )
            ]

        notify_calls = []

        def fake_notify(*args, **kwargs):
            notify_calls.append(args)

        app._escalation_monitor.poll = slow_poll  # type: ignore[method-assign]
        app.notify = fake_notify  # type: ignore[method-assign]

        first = asyncio.create_task(app._poll_escalations())
        await asyncio.sleep(0)  # let `first` enter and acquire the lock
        # Second invocation arrives while first is parked on gate → bails
        # via the locked guard without calling poll.
        await app._poll_escalations()
        assert call_count["polls"] == 1, "Second poll must not invoke poll()"

        gate.set()
        await first

        # Despite two scheduled polls, only one toast was dispatched.
        assert len(notify_calls) == 1

    def test_app_exposes_write_queue(self):
        """Bead 9b: BenchApp owns a WriteQueue accessible via the
        ``write_queue`` property. Screens fetch this to wire panels
        with offline-submit capability."""
        from nthlayer_bench.sre.write_queue import WriteQueue

        app = BenchApp(core_url="http://test:8000")
        assert isinstance(app.write_queue, WriteQueue)
        # Same instance across accesses.
        assert app.write_queue is app.write_queue

    async def test_app_drain_dispatches_toast_on_successful_submissions(self):
        """When the drain timer replays queued notes successfully,
        a toast surfaces the count so the operator gets recovery
        confirmation."""
        from nthlayer_bench.sre.write_queue import DrainResult
        from nthlayer_common.verdicts import create as verdict_create

        app = BenchApp(core_url="http://test:8000")
        # Real enqueue so len(queue) > 0 reaches the drain branch
        # (patching obj.__len__ on the instance doesn't intercept
        # the built-in len() — Python looks up __len__ on the type).
        v = verdict_create(
            subject={"type": "custom", "ref": "case-1", "summary": "x"},
            judgment={"action": "flag", "confidence": 1.0, "reasoning": "x"},
            producer={"system": "nthlayer-bench"},
            metadata={"custom": {"author": "alice"}},
        )
        app._write_queue.enqueue(v, "case-1")

        notify_calls = []

        def fake_notify(message, *, title=None, severity=None, markup=None, **kwargs):
            notify_calls.append({
                "message": message, "title": title,
                "severity": severity, "markup": markup,
            })

        async def fake_drain(client):
            return DrainResult(submitted=2, duplicates=0, remaining=0)

        with patch.object(app._write_queue, "drain", new=fake_drain):
            with patch.object(app, "notify", side_effect=fake_notify):
                await app._drain_write_queue()

        assert len(notify_calls) == 1
        call = notify_calls[0]
        # Assert on the count + structural fields rather than the
        # operator-facing prose (the message text is UX copy that may
        # evolve; severity/markup contracts shouldn't).
        assert "2" in call["message"]
        assert call["severity"] == "information"
        assert call["markup"] is False

    async def test_app_drain_no_toast_when_only_duplicates(self):
        """409 duplicates drop silently — no toast spam during the
        recovery window. Operator sees the queue empty out via the
        panel's pending count, not a toast for each duplicate."""
        from nthlayer_bench.sre.write_queue import DrainResult
        from nthlayer_common.verdicts import create as verdict_create

        app = BenchApp(core_url="http://test:8000")
        v = verdict_create(
            subject={"type": "custom", "ref": "case-1", "summary": "x"},
            judgment={"action": "flag", "confidence": 1.0, "reasoning": "x"},
            producer={"system": "nthlayer-bench"},
            metadata={"custom": {"author": "alice"}},
        )
        app._write_queue.enqueue(v, "case-1")

        notify_calls = []

        def fake_notify(*args, **kwargs):
            notify_calls.append(args)

        async def fake_drain(client):
            return DrainResult(submitted=0, duplicates=3, remaining=0)

        with patch.object(app._write_queue, "drain", new=fake_drain):
            with patch.object(app, "notify", side_effect=fake_notify):
                await app._drain_write_queue()

        assert notify_calls == []

    async def test_app_drain_skips_when_queue_empty(self):
        """No-op cycle: empty queue → no drain call, no toast. The
        timer fires every 5s but only does work when there's work."""
        app = BenchApp(core_url="http://test:8000")
        with patch.object(app._write_queue, "drain") as drain_mock:
            await app._drain_write_queue()
        drain_mock.assert_not_called()

    async def test_app_skips_notification_when_no_new_events(self):
        """No-op cycle: poll returns empty list → no notify calls. The
        toast surface stays quiet so operators only hear about real
        new events."""
        app = BenchApp(core_url="http://test:8000")
        notify_calls = []

        def fake_notify(*args, **kwargs):
            notify_calls.append(args)

        with _empty_case_bench(), patch.object(
            app._escalation_monitor, "poll",
            new=AsyncMock(return_value=[]),
        ):
            async with app.run_test() as pilot:
                with patch.object(app, "notify", side_effect=fake_notify):
                    await app._poll_escalations()
                await pilot.pause()

        assert notify_calls == []

    async def test_deep_link_pop_returns_to_case_bench(self):
        """Launch with --case-id (deep-link from a paging URL), pop the
        case-detail screen → operator lands on the case bench, not the
        app's empty placeholder. CaseBenchScreen is pushed FIRST so the
        bench is always at the bottom of the stack."""
        from nthlayer_bench.screens.case_bench import CaseBenchScreen
        from nthlayer_bench.screens.case_detail import CaseDetailScreen
        from nthlayer_bench.sre.brief import PagingBrief

        brief = PagingBrief(
            case_id="case-XYZ",
            service="fraud-detect",
            severity=2,
            summary="s",
            state="triage_complete",
            awaiting=["investigation", "remediation"],
        )
        app = BenchApp(core_url="http://test:8000", initial_case_id="case-XYZ")
        with _empty_case_bench(), patch(
            "nthlayer_bench.widgets.case_brief.build_paging_brief",
            new=AsyncMock(return_value=brief),
        ):
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                assert isinstance(app.screen, CaseDetailScreen)

                await app.pop_screen()
                await pilot.pause()
                assert isinstance(app.screen, CaseBenchScreen)


class TestOperatorFromCore:
    """opensrm-hz6y: the header names the principal core authenticated."""

    PRINCIPAL = OperatorIdentity("alice-oncall", "alice-oncall")
    NAMED = OperatorIdentity("alice", "a" * 64)

    @contextlib.contextmanager
    def _core(self, *answers):
        """A connected core whose /whoami gives ``answers`` in turn, the last
        one from then on."""
        app = BenchApp(core_url="http://test:8000", identity=self.NAMED)
        given = list(answers)

        async def whoami():
            return WHOAMI[given.pop(0) if len(given) > 1 else given[0]]

        app._client = AsyncMock(whoami=AsyncMock(side_effect=whoami))
        with (
            _empty_case_bench(),
            patch("nthlayer_bench.app.httpx.AsyncClient", return_value=_health(200)),
            patch("nthlayer_bench.app.check_operator", check_operator),
        ):
            yield app

    async def test_connecting_asks_core_who_the_operator_is(self):
        with self._core("token_operator") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                assert app.identity == self.PRINCIPAL
                assert app.named_operator == self.NAMED
                assert app.sub_title == (
                    f"{ConnectionState.CONNECTED.value} · operator: alice-oncall")

    async def test_core_is_asked_again_while_the_bench_runs(self, monkeypatch):
        monkeypatch.setattr("nthlayer_bench.app.OPERATOR_CHECK_SECONDS", 0.01)
        with self._core("open", "token_operator") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                for _ in range(100):
                    if app.identity == self.PRINCIPAL:
                        break
                    await pilot.pause(0.01)
                assert app.identity == self.PRINCIPAL
        assert OPERATOR_CHECK_SECONDS == 30.0  # as documented, before the patch above

    @pytest.mark.parametrize(("health", "asked"), [
        (200, 1), (503, 0), (httpx.ConnectError("refused"), 0),
    ])
    async def test_only_a_connected_core_is_asked(self, health, asked):
        with self._core("open") as app, patch(
            "nthlayer_bench.app.httpx.AsyncClient", return_value=_health(health),
        ):
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                assert app.client.whoami.await_count == asked

    async def test_a_core_that_stops_authenticating_gives_the_name_back(self):
        with self._core("token_operator", "open") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                await app._check_operator()
                assert app.identity == self.NAMED

    @pytest.mark.parametrize(("check", "same_header"), [
        (OperatorCheck(NAMED, problem="no answer"), True),
        # Core refuses everything the Bench asks: the header says so.
        (OperatorCheck(NAMED, problem="refused", unauthorized=True), False),
    ])
    async def test_a_core_that_does_not_say_changes_no_identity(self, check, same_header):
        with self._core("token_operator") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                before = app.sub_title
                app.operator_checked(check)
                assert app.identity == self.PRINCIPAL
                assert (app.sub_title == before) is same_header

    async def test_one_check_at_a_time(self):
        with self._core("open") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                asked = app.client.whoami.await_count
                async with app._operator_lock:
                    await app._check_operator()
                assert app.client.whoami.await_count == asked

    async def test_a_slow_check_does_not_undo_a_newer_answer(self):
        """An a or x asks core itself, without waiting for the app's check."""
        with self._core("open") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                await pilot.pause()
                newer = OperatorCheck(self.PRINCIPAL, WHOAMI["token_operator"].data)

                async def answered_meanwhile():
                    app.operator_checked(newer)
                    return WHOAMI["open"]

                app.client.whoami.side_effect = answered_meanwhile
                await app._check_operator()
                assert app.identity == self.PRINCIPAL

    async def test_a_principal_cannot_break_the_header(self):
        """Core refuses only a blank name or space around it (auth.parse_tokens)."""
        hostile = OperatorIdentity("a\x1b[2J\nb", "a\x1b[2J\nb")
        with self._core("open") as app:
            async with app.run_test() as pilot:
                await pilot.pause()
                app.operator_checked(OperatorCheck(hostile))
                assert app.sub_title.isprintable()
