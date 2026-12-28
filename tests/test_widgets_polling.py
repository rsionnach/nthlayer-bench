"""``PollingPanel``'s timer while another screen covers the panel (opensrm-oicu)."""
from __future__ import annotations

import asyncio

import pytest
from textual.app import App, ComposeResult
from textual.screen import ModalScreen, Screen
from textual.widgets import Static

from nthlayer_bench.widgets.polling import PollingPanel


class _Panel(PollingPanel, Static):
    """Counts its reads. Its own timer never fires in a test, which ticks it."""

    def __init__(self) -> None:
        super().__init__(refresh_seconds=3600)
        self.reads = 0
        self.core_answers = asyncio.Event()
        self.core_answers.set()

    async def _do_refresh(self) -> None:
        self.reads += 1
        await self.core_answers.wait()

    def _render_error(self, message: str) -> None:
        raise AssertionError(message)


class _PanelScreen(Screen):
    def compose(self) -> ComposeResult:
        yield _Panel()


class _Dialog(ModalScreen):
    pass


async def _settle(pilot) -> None:
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


@pytest.fixture
async def shown():
    """The app, and a panel on its top screen that has made its first read."""
    app = App()
    async with app.run_test() as pilot:
        screen = _PanelScreen()
        await app.push_screen(screen)
        await _settle(pilot)
        panel = screen.query_one(_Panel)
        assert panel.reads == 1
        yield pilot, panel


async def test_the_timer_runs_the_check_for_a_covering_screen():
    """The other tests call ``_tick`` themselves."""
    panel = _Panel()
    panel._refresh_seconds = 0.01
    ticks = []

    async def tick() -> None:
        ticks.append(1)

    panel._tick = tick
    app = App()
    async with app.run_test() as pilot:
        await app.mount(panel)
        await pilot.pause(0.1)
    assert ticks


async def test_a_covered_panel_does_not_read_and_reads_at_once_when_shown_again(shown):
    pilot, panel = shown
    await pilot.app.push_screen(Screen())
    await panel._tick()
    await panel._tick()
    assert panel.reads == 1
    await pilot.app.pop_screen()
    await _settle(pilot)
    assert panel.reads == 2
    await panel._tick()
    assert panel.reads == 3
    await pilot.app.push_screen(Screen())  # being covered again is no reason to read
    await _settle(pilot)
    assert panel.reads == 3


async def _covered_during_a_slow_read(pilot, panel) -> asyncio.Task:
    """A read core has not answered yet, and a tick missed since."""
    panel.core_answers.clear()
    slow = asyncio.create_task(panel._tick())
    await pilot.pause()
    await pilot.app.push_screen(Screen())
    await panel._tick()
    assert panel.reads == 2
    return slow


async def test_a_panel_shown_again_during_an_old_read_reads_once_more_after_it(shown):
    pilot, panel = shown
    slow = await _covered_during_a_slow_read(pilot, panel)
    await pilot.app.pop_screen()
    await pilot.pause()
    assert panel.reads == 2  # one read at a time
    panel.core_answers.set()  # ends that read, and not the one after it
    panel.core_answers.clear()
    await pilot.pause()
    assert panel.reads == 3
    # The same again, during that one.
    await pilot.app.push_screen(Screen())
    await panel._tick()
    await pilot.app.pop_screen()
    await pilot.pause()
    panel.core_answers.set()
    await slow
    await _settle(pilot)
    assert panel.reads == 4


async def test_a_read_that_ends_under_a_cover_is_not_followed_by_another(shown):
    pilot, panel = shown
    slow = await _covered_during_a_slow_read(pilot, panel)
    panel.core_answers.set()
    await slow
    assert panel.reads == 2
    await pilot.app.pop_screen()
    await _settle(pilot)
    assert panel.reads == 3


async def test_a_panel_covered_again_before_it_can_read_does_not_read(shown):
    pilot, panel = shown
    await pilot.app.push_screen(Screen())
    await panel._tick()
    pilot.app.pop_screen()
    pilot.app.push_screen(Screen())
    await _settle(pilot)
    assert panel.reads == 1


async def test_a_panel_covered_for_less_than_a_tick_waits_for_its_next(shown):
    """What it shows is no older than between two ticks."""
    pilot, panel = shown
    await pilot.app.push_screen(Screen())
    await pilot.app.pop_screen()
    await _settle(pilot)
    assert panel.reads == 1


async def test_a_panel_behind_a_dialog_goes_on_reading(shown):
    """A modal screen leaves the one below it in view."""
    pilot, panel = shown
    await pilot.app.push_screen(_Dialog())
    await panel._tick()
    assert panel.reads == 2
    await pilot.app.pop_screen()
    await _settle(pilot)
    assert panel.reads == 2


async def test_a_panel_is_covered_by_a_screen_that_has_a_dialog_on_it(shown):
    pilot, panel = shown
    await pilot.app.push_screen(Screen())
    await pilot.app.push_screen(_Dialog())
    await panel._tick()
    assert panel.reads == 1
    await pilot.app.pop_screen()  # the dialog: the panel is still covered
    await _settle(pilot)
    assert panel.reads == 1
    await pilot.app.pop_screen()
    await _settle(pilot)
    assert panel.reads == 2


async def test_a_panel_shown_again_under_a_dialog_reads(shown):
    """The covering screen goes while a dialog opens: the panel is in view."""
    pilot, panel = shown
    await pilot.app.push_screen(Screen())
    await panel._tick()
    await pilot.app.switch_screen(_Dialog())
    await panel._tick()
    assert panel.reads == 2


async def test_a_tick_after_the_panels_screen_has_gone_does_nothing(shown):
    pilot, panel = shown
    await pilot.app.pop_screen()
    await panel._tick()
    assert panel.reads == 1
