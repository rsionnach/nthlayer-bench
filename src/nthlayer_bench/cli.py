"""NthLayer Bench CLI — start the operator TUI."""

import argparse
import os
import sys

from nthlayer_common.api_client import CORE_TOKEN_ENV, CoreAPIClient

from nthlayer_bench import __version__
from nthlayer_bench.sre.drafts import DraftStore
from nthlayer_bench.sre.note_store import DEFAULT_KEEP_DAYS, NoteStore, default_state_dir
from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OPERATOR_ENV,
    operator_identity,
    resolve_operator,
)

# Characters that change a URL's path/query/fragment if interpolated as
# a path segment — reject at the CLI boundary so we don't reshape the
# request to core. The right longer-term fix lives in CoreAPIClient
# (URL-encode path params), tracked separately; this is the bench-side
# defensive guard until that lands.
_FORBIDDEN_CASE_ID_CHARS = ("/", "?", "#")


def _validate_case_id(raw: str | None) -> str | None:
    """Normalise and validate ``--case-id`` from argparse.

    Returns ``None`` for unset / empty / whitespace-only inputs (the
    bench then stays on its default screen). Raises ``SystemExit`` for
    inputs that would reshape the request URL — operators see the error
    and a hint at what's wrong, not a confusing 404.
    """
    if raw is None:
        return None
    case_id = raw.strip()
    if not case_id:
        return None
    if any(ch in case_id for ch in _FORBIDDEN_CASE_ID_CHARS) or case_id.startswith(".."):
        sys.exit(
            f"--case-id {raw!r} contains a path-altering character "
            f"(one of {_FORBIDDEN_CASE_ID_CHARS} or leading '..'). "
            "Use the case ID exactly as core emitted it."
        )
    return case_id


def _keep_days(raw: str) -> int:
    """``--keep-notes``: whole days, at least one, and few enough for a date."""
    try:
        days = int(raw)
    except ValueError:
        days = 0
    if not 1 <= days <= 3650:
        raise argparse.ArgumentTypeError(f"{raw!r} is not a whole number of days from 1 to 3650")
    return days


def main():
    parser = argparse.ArgumentParser(description="NthLayer Bench — operator TUI")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--core-url", default="http://localhost:8000",
                        help="Core API URL (default: http://localhost:8000)")
    parser.add_argument("--case-id", default=None,
                        help="Open the case-detail screen for this case on launch.")
    parser.add_argument("--operator", default=None,
                        help=f"Your name, recorded as the author of your notes and the "
                             f"reviewer of your decisions (default: ${OPERATOR_ENV}, else "
                             f"{DEFAULT_OPERATOR!r}, which may write notes but not approve "
                             f"or reject). Core records a SHA-256 hash of your name, not "
                             f"the name. Not used when core authenticates you by the "
                             f"token in ${CORE_TOKEN_ENV}: it records the token's "
                             f"principal.")
    parser.add_argument("--plaintext-operator", action="store_true",
                        help="Record your name (from --operator or $NTHLAYER_OPERATOR) "
                             "in core as plain text instead of a hash. Not used either when "
                             "core authenticates you by a token.")
    parser.add_argument("--keep-notes", type=_keep_days, default=DEFAULT_KEEP_DAYS,
                        metavar="DAYS",
                        help="How long a note that core did not take is kept on this "
                             "machine, 1 to 3650 days (default: %(default)s). One core "
                             "could not take is sent when your Bench next reaches the same "
                             "core; one it refused is given back to you with its case. An "
                             "older one is deleted when the Bench starts.")

    args = parser.parse_args()

    initial_case_id = _validate_case_id(args.case_id)
    try:
        operator = operator_identity(resolve_operator(args.operator, os.environ),
                                     plaintext=args.plaintext_operator)
    except ValueError as exc:
        sys.exit(str(exc))

    try:
        CoreAPIClient(base_url=args.core_url)
    except ValueError as exc:
        # A token no request could carry. The app makes its client later, and
        # there it would end in a traceback [opensrm-hz6y].
        sys.exit(str(exc))

    note_store, draft_store, no_store_reason = None, None, ""
    try:
        state = default_state_dir(os.environ)
        note_store = NoteStore(state / "notes", args.core_url, keep_days=args.keep_notes)
        draft_store = DraftStore(state / "drafts", args.core_url, keep_days=args.keep_notes)
    except RuntimeError:
        no_store_reason = "you have no home directory"

    from nthlayer_bench.app import BenchApp

    app = BenchApp(core_url=args.core_url, initial_case_id=initial_case_id,
                   identity=operator, note_store=note_store, draft_store=draft_store,
                   no_store_reason=no_store_reason)
    app.run()


if __name__ == "__main__":
    main()
