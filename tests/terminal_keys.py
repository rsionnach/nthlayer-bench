"""Keys as a slow connection delivers them."""
from __future__ import annotations

from textual import events
from textual.app import App


def at_once(app: App, *keys: str) -> None:
    """Several keys in one read: posted as the terminal's driver posts them, so
    that the app hands each on before the last is done with. ``pilot.press``
    waits after each."""
    for key in keys:
        character = " " if key == "space" else key if len(key) == 1 else None
        app.post_message(events.Key(key, character))
