"""Track record — what became of respond's proposals [opensrm-c7ix].

A proposal is a remediation verdict respond wrote that names an action
(``remediation_proposal.proposed_action``; respond's own escalations are
remediation verdicts too, and name none). Its decision is read as core
returns it: rejected when the verdict is reversed, approved when an approval
child names it, else waiting while its outcome is pending.

Reads core only, and works on any deployment. Core has no filter for an
approval's parent and no cursor, so both kinds of verdict are listed newest
first, paged by ``created_at``, and joined here.

``fetch_track_record`` returns one row per proposal. The counts are functions
over a list of rows, so simulated and human decisions, which share one track
record for now (Rob, 2026-12-16), can be counted apart by passing each its own
rows.

Pure async, no Textual. Design: the front door's
docs/superpowers/specs/2026-12-16-night-shift-design.md.
"""
from __future__ import annotations

import enum
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from nthlayer_common.api_client import APIResult, CoreAPIClient

from nthlayer_bench.sre.brief import BriefError, CoreUnreachableError
from nthlayer_bench.sre.operator_identity import is_simulator, reviewer_label
from nthlayer_bench.sre.remediation_approve import APPROVAL, approved_ids
from nthlayer_bench.sre.remediation_proposal import (
    REMEDIATION,
    capped_one_line,
    is_pending,
    proposed_action,
)
from nthlayer_bench.sre.stamps import UNDATED, parse_stamp
from nthlayer_bench.sre.thresholds import one_line, safe_dict
from nthlayer_bench.sre.verdict_fields import confidence_of, custom_of, nonempty_str

# The most core returns for one list (its LIMIT_CAP).
PAGE = 1000
# How many pages of one kind a refresh reads before it stops and says so.
MAX_PAGES = 5
# A rejected proposal is "confident" from here up.
CONFIDENT = 0.7
# Respond stamps a proposal and the Bench its approval, each by its own clock:
# an approval may be dated this much before what it approves.
CLOCK_SKEW = timedelta(minutes=5)
# How much of an action's name a row shows.
_NAME_LIMIT = 24


class TrackRecordError(BriefError):
    """Raised when the track record cannot be built."""


class Range(enum.Enum):
    """Which proposals to count, by when respond made them."""

    DAY = ("last 24 h", timedelta(hours=24))
    WEEK = ("last 7 d", timedelta(days=7))
    ALL = ("all time", None)

    def __init__(self, label: str, span: timedelta | None) -> None:
        self.label = label
        self.span = span

    def next(self) -> Range:
        ranges = list(Range)
        return ranges[(ranges.index(self) + 1) % len(ranges)]


class Decision(enum.Enum):
    """What became of a proposal."""

    APPROVED = "approved"
    REJECTED = "rejected"
    WAITING = "waiting"
    # An outcome that is neither: confirmed or expired with no approval.
    SETTLED = "settled"


@dataclass(frozen=True)
class ProposalRecord:
    """One proposal and its decision."""

    verdict_id: str
    service: str | None
    action: str
    confidence: float | None
    created_at: datetime
    decision: Decision
    # Who decided, as core records them; None when undecided or not recorded.
    reviewer: str | None = None
    decided_at: datetime | None = None
    # Respond's incident, which names the case.
    incident_id: str | None = None

    @property
    def simulated(self) -> bool:
        return is_simulator(self.reviewer)


@dataclass(frozen=True)
class TrackRecord:
    """Every proposal in ``range``, newest first."""

    range: Range
    proposals: tuple[ProposalRecord, ...] = ()
    # Set when core held more than a refresh reads: only proposals made after
    # this are counted.
    counted_since: datetime | None = None


@dataclass(frozen=True)
class Tally:
    """How many proposals met each decision."""

    proposed: int
    approved: int
    rejected: int
    waiting: int
    settled: int

    @property
    def decided(self) -> int:
        return self.approved + self.rejected


# ------------------------------------------------------------------ #
# Counting                                                             #
# ------------------------------------------------------------------ #

def tally(proposals: Iterable[ProposalRecord]) -> Tally:
    decisions = [p.decision for p in proposals]
    return Tally(
        proposed=len(decisions),
        approved=decisions.count(Decision.APPROVED),
        rejected=decisions.count(Decision.REJECTED),
        waiting=decisions.count(Decision.WAITING),
        settled=decisions.count(Decision.SETTLED),
    )


def by_action(proposals: Iterable[ProposalRecord]) -> list[tuple[str, Tally]]:
    """A tally per proposed action, the most proposed first."""
    groups: dict[str, list[ProposalRecord]] = {}
    for proposal in proposals:
        groups.setdefault(proposal.action, []).append(proposal)
    tallies = [(action, tally(group)) for action, group in groups.items()]
    return sorted(tallies, key=lambda row: (-row[1].proposed, row[0]))


def confident_rejected(
    proposals: Iterable[ProposalRecord], *, threshold: float = CONFIDENT
) -> list[ProposalRecord]:
    """Rejected proposals respond was sure of, the last rejected first."""
    rows = [
        p for p in proposals
        if p.decision is Decision.REJECTED
        and p.confidence is not None and p.confidence >= threshold
    ]
    return sorted(rows, key=lambda p: (p.decided_at or UNDATED, p.verdict_id), reverse=True)


# ------------------------------------------------------------------ #
# Reading core                                                         #
# ------------------------------------------------------------------ #

async def fetch_track_record(
    client: CoreAPIClient, range_: Range = Range.DAY, *, now: datetime | None = None
) -> TrackRecord:
    """The track record over ``range_``, taken back from ``now`` (aware;
    default the current time)."""
    start = None if range_.span is None else (now or datetime.now(timezone.utc)) - range_.span
    remediations, remediations_cut = await _fetch_verdicts(client, REMEDIATION, start)
    # An approval is made after what it approves, so those that count are all
    # since the oldest proposal read, less what the two clocks may disagree by.
    oldest = remediations_cut or start
    approvals, approvals_cut = await _fetch_verdicts(
        client, APPROVAL, oldest - CLOCK_SKEW if oldest is not None else None)
    if approvals_cut is not None:
        # The approval of a proposal made this soon after the cut may be dated
        # before it, and so be unread.
        approvals_cut += CLOCK_SKEW

    approval_of: dict[str, dict] = {}
    for approval in approvals:  # newest first, so the one made first is kept
        for remediation_id in approved_ids(approval):
            approval_of[remediation_id] = approval

    cuts = [cut for cut in (remediations_cut, approvals_cut) if cut is not None]
    counted_since = max(cuts, default=None)
    records = [
        _record(verdict, action, approval_of.get(verdict["id"]))
        for verdict in remediations
        if (action := proposed_action(verdict)) is not None
    ]
    return TrackRecord(
        range=range_,
        proposals=tuple(
            r for r in records if counted_since is None or r.created_at > counted_since
        ),
        counted_since=counted_since,
    )


async def _fetch_verdicts(
    client: CoreAPIClient, kind: str, start: datetime | None
) -> tuple[list[dict], datetime | None]:
    """The ``kind`` verdicts since ``start``, newest first, and, when there
    are more than ``MAX_PAGES`` hold, the stamp up to which some are missing."""
    rows: dict[str, dict] = {}
    before: str | None = None
    for _ in range(MAX_PAGES):
        result = await client.get_verdicts(
            verdict_type=kind,
            created_after=start.isoformat() if start is not None else None,
            created_before=before,
            limit=PAGE,
        )
        page = _rows(result, kind)
        for row in page:
            if isinstance(row, dict) and (row_id := nonempty_str(row.get("id"))) is not None:
                rows.setdefault(row_id, row)
        if len(page) < PAGE:
            return list(rows.values()), None
        # Core includes ``before`` itself, so rows that share a stamp are not
        # lost between pages. A page that is all one stamp cannot be passed.
        last = safe_dict(page[-1]).get("created_at")
        if parse_stamp(last) is None:
            raise TrackRecordError(f"get_verdicts({kind}) returned a row with no readable date")
        if last == before:
            break
        before = last
    return list(rows.values()), parse_stamp(before)


def _check(result: APIResult, call: str) -> None:
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    if not result.ok:
        raise TrackRecordError(f"{call} failed: {result.error} (status={result.status_code})")


def _rows(result: APIResult, kind: str) -> list:
    _check(result, f"get_verdicts({kind})")
    if not isinstance(result.data, list):
        raise TrackRecordError(f"get_verdicts({kind}) returned no list")
    return result.data


def _record(verdict: dict, action: str, approval: dict | None) -> ProposalRecord:
    reviewer: object = None
    decided_at: object = None
    if safe_dict(verdict.get("derived")).get("reversed") is True:
        # Also when it was approved first: a reversal has the last word.
        decision = Decision.REJECTED
        override = safe_dict(safe_dict(verdict.get("outcome")).get("override"))
        reviewer, decided_at = override.get("by"), override.get("at")
    elif approval is not None:
        decision = Decision.APPROVED
        reviewer, decided_at = custom_of(approval).get("reviewer"), approval.get("created_at")
    elif is_pending(verdict):
        decision = Decision.WAITING
    else:
        decision = Decision.SETTLED
    return ProposalRecord(
        verdict_id=verdict["id"],
        service=nonempty_str(verdict.get("service")),
        action=action,
        confidence=confidence_of(verdict),
        created_at=parse_stamp(verdict.get("created_at")) or UNDATED,
        decision=decision,
        reviewer=nonempty_str(reviewer),
        decided_at=parse_stamp(decided_at),
        incident_id=nonempty_str(safe_dict(verdict.get("subject")).get("ref")),
    )


async def find_case_id(client: CoreAPIClient, proposal: ProposalRecord) -> str | None:
    """The case ``proposal`` was made on, or None when core has none.

    Read by its id, not looked for among the proposal's ancestors: two cases
    can share a breach.
    """
    if proposal.incident_id is None:
        return None
    # Respond opens every case, under this id (workers ``_case_id``). Quoted,
    # because the client puts it in a path.
    result = await client.get_case(quote(f"case-{proposal.incident_id}", safe=""))
    if result.status_code == 404:
        return None
    _check(result, "get_case")
    return nonempty_str(safe_dict(result.data).get("id"))


# ------------------------------------------------------------------ #
# Rendering                                                            #
# ------------------------------------------------------------------ #

def render_track_record(record: TrackRecord) -> str:
    """Everything but the rejected proposals, which the panel lists."""
    total = tally(record.proposals)
    settled = f"   Settled otherwise {total.settled}" if total.settled else ""
    lines = [
        f"Track record   {record.range.label}   {_count(total.proposed, 'proposal')}",
        f"Approved {total.approved}   Rejected {total.rejected}   Waiting {total.waiting}{settled}",
    ]
    if record.counted_since is not None:
        lines.append(
            f"Core holds more than this screen reads: only proposals after "
            f"{format_stamp(record.counted_since)} are counted."
        )
    simulated = [p for p in record.proposals if p.simulated]
    if simulated:
        names = ", ".join(sorted({one_line(p.reviewer) for p in simulated}))
        lines += [
            f"{len(simulated)} of {_count(total.decided, 'decision')} "
            f"{'was' if len(simulated) == 1 else 'were'} made by a simulator ({names}).",
            "A simulator approves what its answer key accepts, so its approval rate says "
            "nothing more about the proposals.",
        ]
    # The decisions are headings, not words repeated in each row, so that a row
    # fits a terminal of 80 columns.
    columns = ["proposed", "approved", "rejected", "waiting"]
    if total.settled:
        columns.append("settled")
    rows = [
        (capped_one_line(action, _NAME_LIMIT), counts)
        for action, counts in by_action(record.proposals)
    ]
    width = max((len(name) for name, _ in rows), default=0) + 2
    lines += ["", f"{'By action':<{width}}" + "".join(f"  {column}" for column in columns)]
    for name, counts in rows:
        lines.append(f"  {name}".ljust(width) + "".join(
            f"  {getattr(counts, column):>{len(column)}}" for column in columns))
    if not rows:
        lines.append("  (no proposals)")
    return "\n".join(lines)


def rejected_line(proposal: ProposalRecord) -> str:
    """One row of "Confident and rejected"."""
    when = format_stamp(proposal.decided_at) if proposal.decided_at else "at an unknown time"
    by = f" by {reviewer_label(proposal.reviewer)}" if proposal.simulated else ""
    return one_line(
        f"{proposal.service or 'unknown service'}   {capped_one_line(proposal.action, _NAME_LIMIT)} "
        f"at {proposal.confidence:.2f}   rejected {when}{by}"
    )


def format_stamp(stamp: datetime) -> str:
    return stamp.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def _count(number: int, noun: str) -> str:
    return f"{number} {noun}" if number == 1 else f"{number} {noun}s"
