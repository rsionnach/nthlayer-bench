"""Tests for ``nthlayer_bench.sre.operator_identity`` (opensrm-4ohq).

Sources, in order: the ``--operator`` flag, then ``NTHLAYER_OPERATOR``,
then the role label.
"""
from __future__ import annotations

import hashlib

import pytest

from nthlayer_bench.sre import (
    DEFAULT_AUTHOR,
    DEFAULT_OPERATOR,
    OPERATOR_ENV,
    OperatorIdentity,
    is_simulator,
    note_author_label,
    operator_identity,
    resolve_operator,
    reviewer_label,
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
# hash_reviewer. SHA-256 is the override spec's section 4 default
# (nthlayer/docs/roadmap/NTHLAYER_MISSING_CAPABILITIES_SPEC.md, "hashed by
# default (SHA-256)"); the hex digest of the UTF-8 bytes is nthlayer-common's
# hash_reviewer, the wire contract the override-adapter shares. Asserting
# against an independent computation catches the Bench calling the wrong
# thing.


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


@pytest.mark.parametrize("name", ["alice", "Alice Smith", "alice@example.com", "Zo\u00eb"])
def test_a_name_is_recorded_as_its_sha256_hex(name):
    identity = operator_identity(name)
    assert identity == OperatorIdentity(name=name, recorded=_sha256(name))
    assert identity.hashed is True


def test_the_role_label_is_recorded_as_is():
    """The role label names no one; hashing it would hide nothing. A
    deliberate exception, set by opensrm-mww9, to the spec's scenario that
    a reviewer is hashed with no configuration: that scenario is about
    people."""
    identity = operator_identity(DEFAULT_OPERATOR)
    assert identity == OperatorIdentity(DEFAULT_OPERATOR, DEFAULT_OPERATOR)
    assert identity.hashed is False


@pytest.mark.parametrize(("given", "recorded"), [
    (" operator ", DEFAULT_OPERATOR),        # stripped to the label itself
    ("Operator", _sha256("Operator")),       # not the label: a name, hashed
    ("OPERATOR", _sha256("OPERATOR")),
    ("operators", _sha256("operators")),
])
def test_only_the_exact_role_label_is_exempt(given, recorded):
    assert operator_identity(resolve_operator(given, {})).recorded == recorded


@pytest.mark.parametrize("name", ["alice", DEFAULT_OPERATOR])
def test_plaintext_records_the_name_as_given(name):
    identity = operator_identity(name, plaintext=True)
    assert identity == OperatorIdentity(name, name)
    assert identity.hashed is False


def test_the_same_name_always_records_the_same_value():
    """Notes and overrides from one operator must still match each other."""
    assert operator_identity("alice").recorded == operator_identity("alice").recorded
    assert operator_identity("alice").recorded != operator_identity("bob").recorded


# --- own notes by name (opensrm-ss3b) --------------------------------------
# Identities are built directly from (name, recorded) pairs, the recorded
# value computed with hashlib, so these rows do not depend on
# operator_identity being right.

_ALICE = OperatorIdentity("alice", _sha256("alice"))
_ALICE_PLAIN = OperatorIdentity("alice", "alice")
_LABEL = OperatorIdentity(DEFAULT_OPERATOR, DEFAULT_OPERATOR)


@pytest.mark.parametrize(("author", "own", "shown"), [
    (_sha256("alice"), _ALICE, "alice (you)"),        # own hashed note
    ("alice", _ALICE_PLAIN, "alice (you)"),           # own plain-text note
    (_sha256("bob"), _ALICE, _sha256("bob")),         # someone else's hash
    ("alice", _ALICE, "alice"),                       # alice's old plain note,
                                                      # not this identity's value
    (_sha256("alice"), _ALICE_PLAIN, _sha256("alice")),
    ("bob", _ALICE_PLAIN, "bob"),
    (DEFAULT_OPERATOR, _LABEL, DEFAULT_OPERATOR),     # the shared role label
    (DEFAULT_OPERATOR, _ALICE, DEFAULT_OPERATOR),
    (_sha256("alice"), None, _sha256("alice")),       # no identity known
    # A plain-text operator named "unknown" does not claim the notes the
    # parser marks as having no author (reasoning_capture._to_operator_note).
    ("unknown", OperatorIdentity("unknown", "unknown"), "unknown"),
    ("", _ALICE, ""),
])
def test_note_author_label(author, own, shown):
    assert note_author_label(author, own) == shown


# -- a simulator's decisions (opensrm-7hdo) -----------------------------------

@pytest.mark.parametrize(("reviewer", "simulated"), [
    ("nthlayer-sim", True),
    ("operator", False),
    ("alice", False),
    ("nthlayer-simon", False),
    (None, False),
    (["nthlayer-sim"], False),
])
def test_only_a_known_simulator_id_is_a_simulator(reviewer, simulated):
    assert is_simulator(reviewer) is simulated


def test_a_simulator_is_never_named_as_a_person():
    assert reviewer_label("nthlayer-sim") == "nthlayer-sim (simulated)"
    assert reviewer_label("alice") == "alice"
