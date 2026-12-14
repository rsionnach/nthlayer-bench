"""Tests for ``nthlayer_bench.sre.operator_identity`` (opensrm-4ohq).

Sources, in order: the ``--operator`` flag, then ``NTHLAYER_OPERATOR``,
then the role label.
"""
from __future__ import annotations

import pytest

from nthlayer_bench.sre import OPERATOR_ENV, resolve_operator
from nthlayer_bench.sre.reasoning_capture import DEFAULT_AUTHOR


def test_the_env_var_is_named_for_the_ecosystem():
    assert OPERATOR_ENV == "NTHLAYER_OPERATOR"


@pytest.mark.parametrize(
    ("flag", "env", "expected"),
    [
        ("alice", {}, "alice"),
        ("alice", {OPERATOR_ENV: "bob"}, "alice"),
        (None, {OPERATOR_ENV: "bob"}, "bob"),
        ("", {OPERATOR_ENV: "bob"}, "bob"),
        ("   ", {OPERATOR_ENV: "bob"}, "bob"),
        (None, {}, DEFAULT_AUTHOR),
        (None, {OPERATOR_ENV: ""}, DEFAULT_AUTHOR),
        ("  ", {OPERATOR_ENV: " \t "}, DEFAULT_AUTHOR),
        ("  alice  ", {}, "alice"),
        (None, {OPERATOR_ENV: "  bob  "}, "bob"),
        ("Alice Smith", {}, "Alice Smith"),
        ("alice@example.com", {}, "alice@example.com"),
        ("[red]alice[/red]", {}, "[red]alice[/red]"),
        ("Zoë", {}, "Zoë"),
    ],
)
def test_the_first_non_blank_source_wins(flag, env, expected):
    assert resolve_operator(flag, env) == expected


# Inside the name: str.strip() already trims whitespace-class controls
# (\n, \x85,  ) from the ends, so only interior ones reach the check.
@pytest.mark.parametrize(
    "bad",
    ["alice\nsmith", "alice\tsmith", "alice\x1b[31m", "ali\x7fce", "ali\x85ce", "ali ce"],
)
@pytest.mark.parametrize("source", ["flag", "env"])
def test_a_non_printable_name_is_refused_naming_its_source(bad, source):
    flag, env = (bad, {}) if source == "flag" else (None, {OPERATOR_ENV: bad})
    with pytest.raises(ValueError) as caught:
        resolve_operator(flag, env)
    assert str(caught.value).startswith("--operator" if source == "flag" else OPERATOR_ENV)


def test_surrounding_control_whitespace_is_trimmed_not_refused():
    assert resolve_operator("\nalice\x85", {}) == "alice"


def test_a_flag_shadows_a_bad_env_var():
    """The env var is not read once the flag names someone."""
    assert resolve_operator("alice", {OPERATOR_ENV: "bad\nname"}) == "alice"


def test_a_blank_flag_falls_through_to_a_bad_env_var():
    with pytest.raises(ValueError):
        resolve_operator("  ", {OPERATOR_ENV: "bad\nname"})
