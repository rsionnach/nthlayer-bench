"""An input that submits what it held when Enter was pressed."""
from __future__ import annotations

from textual import events
from textual.widgets import Input


class SubmitInput(Input):
    """Textual runs Enter as a binding: the key goes to the input and back to
    the app, which then submits. A key that came with it, in one read over a
    slow connection, is typed meanwhile and submitted too [opensrm-fwpka].
    Handled here, Enter keeps its place among the keys."""

    # Textual calls Input's own _on_key after this one: no super() call.
    async def _on_key(self, event: events.Key) -> None:
        if event.key == "enter":
            event.stop()
            await self.action_submit()
