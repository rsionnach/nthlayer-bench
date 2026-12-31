"""An input whose keys take effect in the order they were pressed."""
from __future__ import annotations

from collections import deque

from textual import events
from textual.dom import DOMNode
from textual.widgets import Input


class OrderedInput(Input):
    """Textual's Input inserts text itself, but every other key (Enter,
    Backspace, an arrow, Escape) goes up to the app first, which then runs what
    it is bound to. Text that came in the same read, over a slow connection,
    overtakes it: Enter then submits a key pressed after it [opensrm-fwpka].

    So text waits here until the app has had each key pressed before it."""

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        # For each key the app has not had yet, oldest first: the text pressed
        # after it and before the next.
        self._waiting: deque[list[events.Key | events.Paste]] = deque()

    async def _on_key(self, event: events.Key) -> None:
        if event.is_printable:
            self._keep_if_waiting(event)
        else:
            self._waiting.append([])
            # Once this handler is done the key goes to the parent. This comes
            # right after it there, and at each node above.
            self.call_next(self._follow, self)

    def _on_paste(self, event: events.Paste) -> None:
        self._keep_if_waiting(event)

    def _keep_if_waiting(self, event: events.Key | events.Paste) -> None:
        if self._waiting:
            self._waiting[-1].append(event)
            event.stop()
            event.prevent_default()  # Input's own handler

    async def _follow(self, node: DOMNode) -> None:
        if node.parent is not None:
            node.parent.call_later(self._follow, node.parent)
            return
        # At the app, which has had the key and run what it is bound to.
        for event in self._waiting.popleft():
            if isinstance(event, events.Key):
                await super()._on_key(event)
            else:
                super()._on_paste(event)


class ReasonInput(OrderedInput):
    """The reason in a dialog that decides. Enter closes the dialog with it.

    Not by way of Input.Submitted: that message comes after any keys that came
    in the same read. An Escape among them then cancelled what Enter had
    decided, and a second Enter closed the screen behind the dialog too
    [opensrm-px6si]."""

    async def action_submit(self) -> None:
        self.screen.dismiss(self.value)
