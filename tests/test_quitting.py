"""``quitting.earlier_keys``: every widget here takes several turns of the event
loop over each key and message, so that nothing is done by luck."""
from __future__ import annotations

import asyncio

import pytest
from terminal_keys import at_once
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.message import Message
from textual.widget import Widget

from nthlayer_bench import quitting


async def _slowly() -> None:
    for _ in range(20):
        await asyncio.sleep(0)


class Leaf(Widget, can_focus=True):
    class Said(Message):
        pass

    async def on_key(self, _event: events.Key) -> None:
        await _slowly()


class Branch(Container):
    async def on_key(self, _event: events.Key) -> None:
        await _slowly()

    async def on_leaf_said(self) -> None:
        await _slowly()
        self.app.heard += 1


class SlowApp(App):
    BINDINGS = [Binding("enter", "say", "Say")]
    AUTO_FOCUS = ""

    def __init__(self) -> None:
        super().__init__()
        self.said = self.heard = 0

    def compose(self) -> ComposeResult:
        with Branch():
            yield Leaf()

    async def action_say(self) -> None:
        await _slowly()
        self.said += 1
        self.query_one(Leaf).post_message(Leaf.Said())


@pytest.mark.parametrize("focus", [True, False])
async def test_the_keys_before_it_and_what_they_send_up_are_done(monkeypatch, focus):
    monkeypatch.setattr(quitting, "KEYS_SECONDS", 10)
    app = SlowApp()
    async with app.run_test() as pilot:
        if focus:
            app.query_one(Leaf).focus()
            await pilot.pause()
        seen = []

        async def quit_() -> None:
            await quitting.earlier_keys(app)
            seen.append((app.said, app.heard))

        at_once(app, "enter", "enter")
        # As ctrl+q runs: at the app, which has handed the keys on.
        app.call_later(lambda: app.run_worker(quit_()))
        async with asyncio.timeout(10):
            while not seen:
                await asyncio.sleep(0.005)
        ((said, heard),) = seen
        assert said == 2
        if focus:  # with none, the messages are not on the way that is waited for
            assert heard == 2


async def test_a_widget_that_is_closing_is_not_waited_for(monkeypatch):
    monkeypatch.setattr(quitting, "KEYS_SECONDS", 60)
    app = SlowApp()
    async with app.run_test() as pilot:
        leaf = app.query_one(Leaf)
        leaf.focus()
        await pilot.pause()
        # What Textual's own returns for it.
        monkeypatch.setattr(leaf, "call_later", lambda *_args: False)
        async with asyncio.timeout(10):
            await quitting.earlier_keys(app)
