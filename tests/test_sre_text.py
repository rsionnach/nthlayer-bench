"""Tests for ``printable``."""
import unicodedata

from nthlayer_bench.sre.text import printable


def test_no_control_character_survives():
    every_control = "".join(chr(c) for c in range(0x110000) if unicodedata.category(chr(c)) == "Cc")
    shown = printable(every_control)
    assert len(every_control) == len(shown) == 65
    assert not any(unicodedata.category(char) == "Cc" for char in shown)


def test_line_breaks_and_tabs_become_spaces():
    assert printable("a\nb\tc\rd") == "a b c d"


def test_everything_else_is_kept():
    text = "\u00a0caso \u00f1 \u6848\u4ef6 team/x [red] \U0001f525"
    assert printable(text) == text
