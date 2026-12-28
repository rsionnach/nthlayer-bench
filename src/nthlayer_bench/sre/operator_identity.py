"""Who is operating the Bench [opensrm-4ohq].

The Bench records its operator as the author of a note and the reviewer of a
decision. Where core authenticates the Bench's token, that is the token's
principal (``operator_check``) [opensrm-hz6y]. This module is about the name
the operator gives, used where core authenticates no one. With none given it
is the role label ``DEFAULT_OPERATOR`` ("operator"), which may write notes but
not decide (``reasoning_capture.DEFAULT_AUTHOR`` is the same label, under the
name the note code has always used).

The name comes from, in order: the ``--operator`` flag, the
``NTHLAYER_OPERATOR`` environment variable, then the role label. A blank
source (unset, empty or whitespace) falls through to the next one.

Core stores whatever the Bench sends, as is (the Bench's override wire is
``pre_redacted``), so the Bench applies the override spec's section 4
privacy default itself [opensrm-mww9]: a real name is recorded as
``hash_reviewer(name)`` unless the operator opts in to plain text. The
role label is not a person and is recorded as is.

The hash is a pseudonym, not anonymity: it is unsalted, so anyone who
guesses a name can hash it and match it. And the name is hashed exactly as
given, with no case folding or Unicode normalisation, as the
override-adapter does, so the two record one person the same way only if
they are given the same string.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nthlayer_common.overrides import hash_reviewer

DEFAULT_OPERATOR = "operator"
OPERATOR_ENV = "NTHLAYER_OPERATOR"
# What the note feed shows for a note core returned with no author
# (reasoning_capture._to_operator_note); it names no one either.
UNKNOWN_AUTHOR = "unknown"
# Reviewers that are programs standing in for an operator, not people: Night
# Shift's simulated operator [opensrm-7hdo]. The Bench marks their decisions.
SIMULATORS = frozenset({"nthlayer-sim"})


def resolve_operator(flag: str | None, environ: Mapping[str, str]) -> str:
    """The operator's name: ``flag``, else ``environ[OPERATOR_ENV]``, else
    ``DEFAULT_OPERATOR``, each stripped of surrounding whitespace.

    Raises ``ValueError`` naming the source when the chosen name holds a
    character that is not printable (a newline, a tab, an escape code, or
    a space other than the plain one, such as a no-break space):
    the name is stored in core verbatim and shown on one line in the note
    history, so it is refused rather than quietly rewritten.
    """
    for source, raw in (("--operator", flag), (OPERATOR_ENV, environ.get(OPERATOR_ENV))):
        name = (raw or "").strip()
        if not name:
            continue
        if not name.isprintable():
            raise ValueError(
                f"{source} {raw!r} contains a non-printable character "
                "(unusual spaces, such as a no-break space, count); "
                "use a plain name, such as a username"
            )
        return name
    return DEFAULT_OPERATOR


@dataclass(frozen=True)
class OperatorIdentity:
    """The operator as shown on this machine (``name``) and as recorded in
    core (``recorded``, the author of notes and the reviewer of
    decisions)."""

    name: str
    recorded: str

    @property
    def hashed(self) -> bool:
        return self.recorded != self.name


def operator_identity(name: str, *, plaintext: bool = False) -> OperatorIdentity:
    """``name`` as core will record it [opensrm-mww9].

    Hashed with nthlayer-common's ``hash_reviewer`` (SHA-256 hex) unless
    ``plaintext`` is set or ``name`` is the role label ``DEFAULT_OPERATOR``,
    which names no one. Notes and overrides use the same value, so one
    operator's notes and rejects still match each other.
    """
    if plaintext or name == DEFAULT_OPERATOR:
        return OperatorIdentity(name=name, recorded=name)
    return OperatorIdentity(name=name, recorded=hash_reviewer(name))


def note_author_label(author: str, own: OperatorIdentity | None) -> str:
    """How the note history names a note's author [opensrm-ss3b].

    The operator's own notes are stored under ``own.recorded``, a hash
    unless they opted in to plain text, so they read as the name they gave
    with " (you)". This is local display only; core keeps the recorded
    value. The role label is shared by every operator who gave no name, and
    ``UNKNOWN_AUTHOR`` stands in for a note that has no author, so a note
    under either may be someone else's even when it matches a plain-text
    name: both are shown as stored, as is every other author.
    """
    if (own is not None and own.name not in (DEFAULT_OPERATOR, UNKNOWN_AUTHOR)
            and author == own.recorded):
        return f"{own.name} (you)"
    return author


def is_simulator(reviewer: object) -> bool:
    """Whether a decision's recorded reviewer is a known simulator."""
    return isinstance(reviewer, str) and reviewer in SIMULATORS


def reviewer_label(reviewer: str) -> str:
    """How the Bench names who decided: a simulator never reads as a person."""
    return f"{reviewer} (simulated)" if is_simulator(reviewer) else reviewer
