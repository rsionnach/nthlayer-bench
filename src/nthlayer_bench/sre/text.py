"""Make text from core safe to show on a terminal."""
from __future__ import annotations

_CONTROLS = {code: "\ufffd" for code in (*range(0x20), *range(0x7F, 0xA0))}
_CONTROLS.update({ord(char): " " for char in "\t\n\r"})


def printable(text: str) -> str:
    """*text* with its control characters replaced, one for one.

    Core stores ids and summaries exactly as sent, and an escape sequence in
    one would otherwise reach the terminal and clear it or set its title.
    For display only: send core the text it sent us.
    """
    return text.translate(_CONTROLS)
