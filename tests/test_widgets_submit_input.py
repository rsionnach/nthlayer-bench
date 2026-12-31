"""Enter sends what the input held when it was pressed [opensrm-fwpka]."""
from __future__ import annotations

import pytest
from terminal_keys import at_once
from textual.app import App, ComposeResult
from textual.widgets import Input

from nthlayer_bench.widgets.submit_input import SubmitInput


class _Form(App):
    def __init__(self) -> None:
        super().__init__()
        self.sent: list[str] = []

    def compose(self) -> ComposeResult:
        yield SubmitInput("a note", select_on_focus=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.sent.append(event.value)


@pytest.mark.parametrize(("keys", "sent", "left"), [
    (["enter"], ["a note"], "a note"),
    (["enter", "x"], ["a note"], "a notex"),
    (["x", "enter", "y"], ["a notex"], "a notexy"),
    (["enter", "backspace"], ["a note"], "a not"),
    (["enter", "x", "enter"], ["a note", "a notex"], "a notex"),
])
async def test_enter_sends_what_was_there_when_it_was_pressed(keys, sent, left):
    app = _Form()
    async with app.run_test() as pilot:
        note = app.query_one(Input)
        note.focus()
        await pilot.pause()
        at_once(app, *keys)
        await pilot.pause()
        await pilot.pause()
        assert (app.sent, note.value) == (sent, left)
