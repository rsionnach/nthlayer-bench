"""Tests for ``nthlayer_bench.sre.operator_identity`` (opensrm-4ohq).

Sources, in order: the ``--operator`` flag, then ``NTHLAYER_OPERATOR``,
then the role label.
"""
from __future__ import annotations

import pytest
import hashlib

from nthlayer_bench.sre import (
    DEFAULT_AUTHOR,
    DEFAULT_OPERATOR,
    OPERATOR_ENV,
    OperatorIdentity,
    operator_identity,
    resolve_operator,
)


def test_the_env_var_is_named_for_the_ecosystem():
    assert OPERATOR_ENV == "NTHLAYER_OPERATOR"


def test_the_note_author_default_is_the_operator_role_label():
    assert DEFAULT_OPERATOR == DEFAULT_AUTHOR == "operator"


@pytest.mark.parametrize(
    ("flag", "env", "expected"),
    [
        ("alice", {}, "alice"),
        ("alice", {OPERATOR_ENV: "bob"}, "alice"),
        (None, {OPERATOR_ENV: "bob"}, "bob"),
        ("", {OPERATOR_ENV: "bob"}, "bob"),
        ("   ", {OPERATOR_ENV: "bob"}, "bob"),
        (None, {}, DEFAULT_OPERATOR),
        (None, {OPERATOR_ENV: ""}, DEFAULT_OPERATOR),
        ("  ", {OPERATOR_ENV: " \t "}, DEFAULT_OPERATOR),
        ("  alice  ", {}, "alice"),
        (None, {OPERATOR_ENV: "  bob  "}, "bob"),
        ("Alice Smith", {}, "Alice Smith"),
        ("alice@example.com", {}, "alice@example.com"),
        ("[red]alice[/red]", {}, "[red]alice[/red]"),
        ("Zo\u00eb", {}, "Zo\u00eb"),
        ("Zoe\u0308", {}, "Zoe\u0308"),  # a combining mark is printable
    ],
)
def test_the_first_non_blank_source_wins(flag, env, expected):
    assert resolve_operator(flag, env) == expected


# Inside the name: str.strip() already trims whitespace-class controls
# (\n, \x85, \u2028) from the ends, so only interior ones reach the check.
@pytest.mark.parametrize(
    "bad",
    ["alice\nsmith", "alice\tsmith", "alice\x1b[31m", "ali\x7fce", "ali\x85ce", "ali\u2028ce",
        "alice\u00a0smith",  # no-break space, as pasted from a document
        "ali\u200bce",  # zero-width space
        "\u202ealice",  # right-to-left override
    ],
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


# --- recorded identity (opensrm-mww9) ------------------------------------
# The expected digests are computed here with hashlib, not with common's
# hash_reviewer: the override spec section 4 default is a SHA-256 hex of the
# reviewer string, and nthlayer-common implements it; asserting against an
# independent computation catches the Bench calling the wrong thing.


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("name", ["alice", "Alice Smith", "alice@example.com", "Zo\u00eb"])
def test_a_name_is_recorded_as_its_sha256_hex(name):
    identity = operator_identity(name)
    assert identity == OperatorIdentity(name=name, recorded=_sha256(name))
    assert identity.hashed is True


def test_the_role_label_is_recorded_as_is():
    """The role label names no one; hashing it would hide nothing."""
    identity = operator_identity(DEFAULT_OPERATOR)
    assert identity == OperatorIdentity(DEFAULT_OPERATOR, DEFAULT_OPERATOR)
    assert identity.hashed is False


@pytest.mark.parametrize("name", ["alice", DEFAULT_OPERATOR])
def test_plaintext_records_the_name_as_given(name):
    identity = operator_identity(name, plaintext=True)
    assert identity == OperatorIdentity(name, name)
    assert identity.hashed is False


def test_the_same_name_always_records_the_same_value():
    """Notes and overrides from one operator must still match each other."""
    assert operator_identity("alice").recorded == operator_identity("alice").recorded
    assert operator_identity("alice").recorded != operator_identity("bob").recorded
