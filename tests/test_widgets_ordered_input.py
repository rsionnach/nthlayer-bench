"""Keys that arrive at once take effect in the order they were pressed
[opensrm-fwpka]."""
from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from terminal_keys import at_once
from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.widgets import Button, Input

from nthlayer_bench.widgets.ordered_input import OrderedInput


class _Form(App):
    BINDINGS = [Binding("escape,x", "app.leave")]

    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def compose(self) -> ComposeResult:
        with Vertical():
            yield OrderedInput("a note", select_on_focus=False)
            yield Input(id="other")
            yield Button()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.sent.append(event.value)

    def action_leave(self) -> None:
        self.sent.append(f"left at {self.query_one(OrderedInput).value}")


@asynccontextmanager
async def _form():
    app = _Form()
    async with app.run_test() as pilot:
        note = app.query_one(OrderedInput)
        note.focus()
        await pilot.pause()
        yield app, note, pilot


# Not Enter before Escape: a submit is a message, which the app gets later than
# what Escape is bound to, however the keys arrive.
KEYS = [
    ["enter"],
    ["enter", "x"],
    ["x", "enter", "y"],
    ["enter", "backspace"],
    ["backspace", "enter"],
    ["x", "y", "backspace", "enter"],
    ["backspace", "x", "enter", "y"],
    ["enter", "x", "enter"],
    ["enter", "x", "backspace", "y", "enter", "z"],
    ["home", "x", "enter"],
    ["left", "left", "x", "y", "end", "z", "enter", "space"],
    ["ctrl+u", "n", "e", "w", "enter"],
    ["shift+home", "x", "enter"],
    ["escape", "x"],
    ["escape", "enter", "x"],
    ["f1", "x", "enter"],  # bound to nothing
]


@pytest.mark.parametrize("keys", KEYS, ids=" ".join)
async def test_at_once_is_the_same_as_one_by_one(keys):
    async with _form() as (app, note, pilot):
        await pilot.press(*keys)
        await pilot.pause()
        one_by_one = (app.sent, note.value, note.cursor_position)
    async with _form() as (app, note, pilot):
        at_once(app, *keys)
        await pilot.pause()
        await pilot.pause()
        assert (app.sent, note.value, note.cursor_position) == one_by_one


@pytest.mark.parametrize(("keys", "sent", "left"), [
    (["enter", "x"], ["a note"], "a notex"),
    (["x", "y", "backspace", "enter"], ["a notex"], "a notex"),
    (["enter", "x", "enter"], ["a note", "a notex"], "a notex"),
    (["x", "escape", "y"], ["left at a notex"], "a notexy"),
], ids=str)
async def test_what_that_is(keys, sent, left):
    async with _form() as (app, note, pilot):
        at_once(app, *keys)
        await pilot.pause()
        await pilot.pause()
        assert (app.sent, note.value) == (sent, left)


async def test_text_pasted_after_enter_waits_too():
    async with _form() as (app, note, pilot):
        at_once(app, "enter")
        app.post_message(events.Paste(", pasted"))
        at_once(app, "x")
        await pilot.pause()
        await pilot.pause()
        assert (app.sent, note.value) == (["a note"], "a note, pastedx")


async def test_text_after_a_key_that_moves_the_focus_is_not_kept_for_ever():
    """Enter then acts elsewhere, and this input never submits."""
    async with _form() as (app, note, pilot):
        at_once(app, "tab", "enter", "x")
        await pilot.pause()
        await pilot.pause()
        assert (app.sent, note.value) == ([""], "a notex")
        note.focus()
        await pilot.press("y")
        assert note.value == "a notexy"


async def test_text_that_waited_presses_nothing_elsewhere():
    """An x typed here is no x on what has the focus by then."""
    async with _form() as (app, note, pilot):
        at_once(app, "shift+tab", "x")
        await pilot.pause()
        await pilot.pause()
        assert isinstance(app.focused, Button)
        assert (app.sent, note.value) == ([], "a notex")
