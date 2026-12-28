"""Ask core who the operator is, and whether they may decide [opensrm-hz6y].

Decision D3 (nthlayer/docs/superpowers/decisions/authentication-and-identity.md,
part 5): the operator's identity comes from the token the Bench sends, as
``GET /whoami`` gives it. The name from ``--operator`` counts only where core
authenticates no one, and there an approval or a reject still needs a real
name: the role label names no one.
"""
from __future__ import annotations

import enum
import logging
from dataclasses import dataclass

import httpx
from nthlayer_common.api_client import CORE_TOKEN_ENV, APIResult, CoreAPIClient, Whoami

from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OPERATOR_ENV,
    OperatorIdentity,
)
from nthlayer_bench.sre.thresholds import describe_exception, one_line, short_reason

logger = logging.getLogger(__name__)

# The role core requires of whoever approves (its auth.APPROVAL_ROLES).
APPROVER_ROLE = "operator"


@dataclass(frozen=True)
class OperatorCheck:
    """What core said when asked who the operator is."""

    # Who to record as the author of notes and the reviewer of decisions. The
    # name as given unless core named a principal.
    identity: OperatorIdentity
    # None when core did not say, and for a core older than /whoami, which
    # authenticates no one.
    whoami: Whoami | None = None
    # Why core did not say; "" when it did.
    problem: str = ""
    # Core refused the Bench's token, or its lack of one: it refuses every
    # other request too.
    unauthorized: bool = False

    @property
    def authenticated(self) -> bool:
        """``identity`` is the principal core holds the token to be."""
        return self.whoami is not None and self.whoami.authenticated


async def check_operator(client: CoreAPIClient, named: OperatorIdentity) -> OperatorCheck:
    """Ask core who the operator is; ``named`` is who they said they are.

    Never raises: a failure is an answer with a ``problem``.
    """
    try:
        result = await client.whoami()
    except Exception as exc:
        if not isinstance(exc, httpx.RequestError):
            logger.exception("operator_check_failed")
        return OperatorCheck(named, problem=describe_exception(exc))
    if result.ok:
        whoami: Whoami = result.data
        if not whoami.authenticated:
            return OperatorCheck(named, whoami)
        # In plain text: core stores the principal so on every record
        # (``recorded_by``), so a hash would hide nothing.
        return OperatorCheck(OperatorIdentity(whoami.principal, whoami.principal), whoami)
    if result.status_code == 404:
        return OperatorCheck(named)
    return OperatorCheck(
        named, problem=_problem(result), unauthorized=result.status_code == 401)


def _problem(result: APIResult) -> str:
    if result.status_code == 401:
        # Common's client says whether it had a token to send.
        sent = result.detail["token_sent"]
        return (f"it does not accept the token in {CORE_TOKEN_ENV}" if sent
                else f"it needs a token in {CORE_TOKEN_ENV}") + ", read when the Bench starts"
    if result.status_code == 0:
        return "no answer"
    return short_reason(f"status={result.status_code}: {result.error}")


class Refusal(enum.Enum):
    """Why the Bench does not offer an approval or a reject."""

    UNKNOWN_OPERATOR = "unknown_operator"  # core did not say who the operator is
    UNNAMED_OPERATOR = "unnamed_operator"  # no authentication, and no name given
    NOT_ALLOWED = "not_allowed"            # the token's roles do not allow it


def decision_refusal(check: OperatorCheck, *, approving: bool) -> Refusal | None:
    """Why the operator may not approve (or, not ``approving``, reject), or
    None. Core enforces the roles itself; asked first, it saves the operator
    a dialog that can only fail."""
    if check.problem:
        return Refusal.UNKNOWN_OPERATOR
    if not check.authenticated:
        return Refusal.UNNAMED_OPERATOR if check.identity.name == DEFAULT_OPERATOR else None
    allowed = APPROVER_ROLE in check.whoami.roles if approving else check.whoami.can_write
    return None if allowed else Refusal.NOT_ALLOWED


def refusal_message(refusal: Refusal, check: OperatorCheck, *, approving: bool) -> str:
    """What the operator reads; every case sent nothing."""
    if refusal is Refusal.UNKNOWN_OPERATOR:
        return f"Core did not say who you are: {check.problem}. Nothing was sent."
    if refusal is Refusal.UNNAMED_OPERATOR:
        return ("A decision needs a name: restart the Bench with --operator NAME, "
                f"or set {OPERATOR_ENV}. Nothing was sent. Notes need no name.")
    decide = "approve" if approving else "reject"
    role = "operator" if approving else "operator or writer"
    return (f"Core knows you as {one_line(check.identity.name)}, whose roles do not allow you "
            f"to {decide}: it takes the {role} role. Nothing was sent.")
