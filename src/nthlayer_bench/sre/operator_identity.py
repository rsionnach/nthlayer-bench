"""Who is operating the Bench [opensrm-4ohq].

The Bench records its operator in two places: the author of an operator
note and the reviewer of a reject override. Both used the role label
``DEFAULT_OPERATOR`` ("operator") until the operator could name themselves;
it is still the name when none is given (``reasoning_capture.DEFAULT_AUTHOR``
is the same label, under the name the note code has always used).

The name comes from, in order: the ``--operator`` flag, the
``NTHLAYER_OPERATOR`` environment variable, then the role label. A blank
source (unset, empty or whitespace) falls through to the next one.

Core stores whatever the Bench sends, as is; it does not hash a name the
Bench sends (the Bench's override wire is ``pre_redacted``). Hashing by
default is opensrm-mww9, which ships together with this.
"""
from __future__ import annotations

from collections.abc import Mapping

DEFAULT_OPERATOR = "operator"
OPERATOR_ENV = "NTHLAYER_OPERATOR"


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
