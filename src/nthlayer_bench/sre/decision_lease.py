"""One decision on a case at a time, across every Bench [opensrm-o6c5].

Core decides who may write, and keeps a second approval of a proposal out by
its fixed id. Nothing kept an approve and a reject of two operators from both
landing, each made without knowing of the other. :func:`decide_once` does:
under a lease only one Bench holds, it looks at the case again, and writes
only if no one decided since the operator was asked.

The lease is one of core's named leases (``POST /leases/{name}``), not the
case lease (``PUT /cases/{id}/lease``). That one moves the case out of
``state=pending``, which is the queue; takes the caller's clock; cannot be
renewed by its holder; and may be released by anyone.

It is held for the check and the write, never while a dialog is open: an
operator who walks away from a dialog must not keep the others from acting.
Decision: nthlayer/docs/superpowers/decisions/bench-decision-lease.md.
"""
from __future__ import annotations

import asyncio
import enum
import hashlib
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime
from typing import TypeVar
from uuid import uuid4

import httpx
from nthlayer_common.api_client import APIResult, CoreAPIClient

from nthlayer_bench.sre.brief import BriefError
from nthlayer_bench.sre.remediation_proposal import Ineligible, core_reason
from nthlayer_bench.sre.stamps import parse_stamp
from nthlayer_bench.sre.thresholds import one_line

logger = logging.getLogger(__name__)

T = TypeVar("T")

# This Bench, to core. Not the operator's name: one person may run two, and
# core records who took the lease from the token. Random, so it names no one.
HOLDER = f"nthlayer-bench-{uuid4().hex}"

# The lease has to outlast the check and one write with all of common's retries
# (about four minutes at worst): a decision that lands after it ran out is one
# another Bench did not see. A reject's second call, the resolve, may outlast
# it: the override before it is what decides. The lease ends by itself when a
# Bench stops halfway, and that long the case cannot be decided elsewhere.
LEASE_SECONDS = 360
CHECK_SECONDS = 30
# Releasing is a courtesy to the next operator: it never holds up the result.
RELEASE_SECONDS = 5
# Core's LEASE_NAME_MAX. It does not limit a case's id.
_NAME_MAX = 256


class NotSentReason(enum.Enum):
    """Why a decision was not written. Nothing was sent to core."""

    BUSY = "busy"              # another Bench is writing its decision on this case
    CHANGED = "changed"        # the case no longer takes this decision
    UNREAD = "unread"          # the case could not be read again
    UNANSWERED = "unanswered"  # core did not answer about the lease, or with a 5xx
    REFUSED = "refused"        # core refused the lease


@dataclass(frozen=True)
class NotSent:
    """A decision that was not written, and why."""

    reason: NotSentReason
    # CHANGED only: what the case says now.
    why: Ineligible | None = None
    # REFUSED only: core's words.
    core_reason: str | None = None
    # BUSY only: when the other Bench's lease runs out, by core's clock. None
    # when core did not say.
    free_at: datetime | None = None
    # UNANSWERED only, for the log: core's error, or the transport's.
    problem: str | None = None


def when_free(free_at: datetime) -> str:
    """What to tell an operator whose decision another Bench holds up. That
    Bench is normally done in a moment: the time counts if it stopped halfway.
    A time of day, not a wait: this machine's clock may not be core's."""
    return ("If their Bench has stopped, the case is free again at"
            f" {free_at:%H:%M:%S} UTC by core's clock.")


def lease_name(case_id: str) -> str:
    name = f"bench-decision-{case_id}"
    if len(name) <= _NAME_MAX:
        return name
    digest = hashlib.sha256(case_id.encode(errors="surrogatepass")).hexdigest()
    return f"bench-decision-{digest}"


def _not_granted(answer: APIResult, case_id: str) -> NotSent | None:
    """None when the decision may go on."""
    if answer.ok:
        return None
    code = answer.status_code
    if code == 404:
        # A core before 5.3.0 has no named leases; the check is still made.
        logger.warning("decision_lease_unavailable case_id=%s", one_line(case_id))
        return None
    if code == 409:
        detail = answer.detail if isinstance(answer.detail, dict) else {}
        return NotSent(NotSentReason.BUSY, free_at=parse_stamp(detail.get("expires_at")))
    if 400 <= code < 500:
        return NotSent(NotSentReason.REFUSED, core_reason=core_reason(answer))
    return NotSent(NotSentReason.UNANSWERED, problem=one_line(f"{code} {answer.error}"))


async def _check(changed: Callable[[], Awaitable[Ineligible | None]]) -> NotSent | None:
    try:
        async with asyncio.timeout(CHECK_SECONDS):
            why = await changed()
    except (BriefError, httpx.RequestError, TimeoutError):
        return NotSent(NotSentReason.UNREAD)
    return None if why is None else NotSent(NotSentReason.CHANGED, why=why)


async def _release(client: CoreAPIClient, case_id: str) -> None:
    """Never raises: the decision stands whatever becomes of the lease."""
    try:
        async with asyncio.timeout(RELEASE_SECONDS):
            answer = await client.release_named_lease(lease_name(case_id), HOLDER)
        problem = None if answer.ok or answer.status_code == 404 else answer.error
    except Exception as exc:
        problem = type(exc).__name__
    if problem is not None:
        logger.warning("decision_lease_not_released case_id=%s problem=%s",
                       one_line(case_id), one_line(problem))


async def decide_once(
    client: CoreAPIClient,
    case_id: str,
    *,
    changed: Callable[[], Awaitable[Ineligible | None]],
    write: Callable[[], Awaitable[T]],
) -> T | NotSent:
    """``write()``'s result, or why it was not called.

    ``changed`` reads the case again and says why it no longer takes the
    decision, None when it does. Raises what ``write`` raises.
    """
    try:
        unsent = _not_granted(
            await client.acquire_named_lease(lease_name(case_id), HOLDER, LEASE_SECONDS),
            case_id)
    except httpx.RequestError as exc:
        unsent = NotSent(NotSentReason.UNANSWERED, problem=type(exc).__name__)
    if unsent is None:
        # Released also after a write core did not confirm: an outage must not
        # keep the others from deciding too.
        try:
            unsent = await _check(changed)
            if unsent is None:
                return await write()
        finally:
            await _release(client, case_id)
    elif unsent.reason is NotSentReason.UNANSWERED:
        # Core may have granted it and only the answer was lost.
        await _release(client, case_id)
    logger.warning("decision_not_sent case_id=%s reason=%s why=%s core_reason=%s"
                   " free_at=%s problem=%s",
                   one_line(case_id), unsent.reason.value,
                   unsent.why.value if unsent.why else None, unsent.core_reason,
                   unsent.free_at.isoformat() if unsent.free_at else None, unsent.problem)
    return unsent
