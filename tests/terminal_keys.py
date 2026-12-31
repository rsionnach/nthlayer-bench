"""Keys as a slow connection delivers them."""
from __future__ import annotations

from textual import events
from textual._xterm_parser import XTermParser
from textual.app import App

# What a terminal sends for them. Escape as the terminals do that tell it from
# the start of a sequence (the Kitty keyboard protocol): a bare one followed by
# another key in the same read is no Escape to Textual.
_BYTES = {
    "enter": "\r", "backspace": "\x7f", "escape": "\x1b[27u", "tab": "\t", "shift+tab": "\x1b[Z",
    "left": "\x1b[D", "home": "\x1b[H", "end": "\x1b[F", "shift+home": "\x1b[1;2H",
    "ctrl+q": "\x11", "ctrl+u": "\x15", "f1": "\x1bOP", "space": " ",
}


def at_once(app: App, *keys: str) -> None:
    """Several keys in one read: as Textual's own parser reads them, posted as
    its driver posts them, so that the app hands each on before the last is done
    with. ``pilot.press`` waits after each."""
    read = "".join(_BYTES.get(key, key) for key in keys)
    pressed = [event for event in XTermParser().feed(read) if isinstance(event, events.Key)]
    assert [event.key for event in pressed] == list(keys)
    for event in pressed:
        app.post_message(event)
