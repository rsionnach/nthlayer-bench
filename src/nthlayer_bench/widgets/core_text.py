"""The widget for text that came from core."""
from __future__ import annotations

from textual.widgets import Static

from nthlayer_bench.sre.thresholds import plain_text


class CoreText(Static):
    """Shows text as text, whoever wrote it.

    Agents, operators and outside systems write what core returns. Nothing in
    it is read as markup, and control characters are escaped, so it cannot
    send the operator's terminal a command [opensrm-hqe8]. Line breaks stay.
    """

    def __init__(self, text: str = "", *, id: str | None = None) -> None:
        super().__init__(plain_text(text), id=id, markup=False)

    def update(self, content: str = "", *, layout: bool = True) -> None:
        super().update(plain_text(content), layout=layout)
