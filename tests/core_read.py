"""What core returns for a verdict read, and the outcome child it writes.

Both are COPIES of nthlayer-core's rules, read from its source (4.2.0 to
4.4.4) and nthlayer-core's CLAUDE.md hard rule 2, not from bench [opensrm-5lo1, opensrm-i0jq]:

- ``core_read``: ``store.py`` ``_with_derived``. Every verdict read
  (``get_verdict``, ``query_verdicts``, ``descendants_of``) returns the
  verdict's outcome in effect and ``derived = {reversed,
  outcome_in_effect_id}``. An outcome child names the verdict by an
  ``outcome_of`` relation, or is a legacy ``outcome_resolution`` row naming it
  in ``parent_ids`` with no ``outcome_of`` relation; the child in effect has
  the latest parsed ``created_at`` (``_receipt_key``: a naive stamp read as
  UTC, an unparseable one ranked last), a tie going to the row stored last
  (core's rowid; here, list order). ``reversed``: a ``reverses`` relation names the verdict,
  or its stored status is ``overridden`` and it names nothing by
  ``outcome_of`` or ``reverses`` (overridden in place before opensrm-9pz6).
- ``outcome_child``: ``server.py`` ``_child_of`` (``_outcome_child``,
  ``_override_child``), a common ``Verdict`` serialised by ``to_dict``,
  without the mirrored top-level ``outcome_status``, ``resolution`` and
  ``reasoning`` that opensrm-i0jq has core drop.

If core changes, these copies do not notice; the front door's three-tier
harness asserts the real seam.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable
from datetime import datetime, timezone

from nthlayer_common.verdicts.models import (
    Judgment,
    Outcome,
    Override,
    Producer,
    Relation,
    Subject,
    Verdict,
)
from nthlayer_common.verdicts.serialise import to_dict


def _targets(verdict: dict, kinds: set[str]) -> set[str]:
    relations = verdict.get("relations")
    if not isinstance(relations, list):
        return set()
    return {r["id"] for r in relations if isinstance(r, dict) and r.get("kind") in kinds}


def _is_outcome_child_per_core(child: dict, verdict_id: str) -> bool:
    if verdict_id in _targets(child, {"outcome_of"}):
        return True
    return (child.get("type") == "outcome_resolution"
            and verdict_id in (child.get("parent_ids") or [])
            and not _targets(child, {"outcome_of"}))


_NO_TIMESTAMP = datetime.min.replace(tzinfo=timezone.utc)


def _receipt_key(child: dict, received: int) -> tuple[bool, datetime, int]:
    """store.py ``_receipt_key`` / ``_child_timestamp``: latest parsed
    ``created_at`` (a naive one read as UTC), then the row stored last; a
    missing or unparseable stamp ranks below every parsed one."""
    raw = child.get("created_at")
    ts = None
    if isinstance(raw, str):
        try:
            ts = datetime.fromisoformat(raw)
        except ValueError:
            ts = None
        if ts is not None and ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
    return (ts is not None, ts or _NO_TIMESTAMP, received)


def core_read(stored: dict, rows: Iterable[dict]) -> dict:
    """``stored`` as core returns it, ``rows`` being every verdict core holds
    in the order it stored them."""
    rows = list(rows)
    verdict = copy.deepcopy(stored)
    vid = verdict.get("id")
    reversed_ = any(vid in _targets(v, {"reverses"}) for v in rows)
    stored_outcome = stored.get("outcome")
    if (isinstance(stored_outcome, dict) and stored_outcome.get("status") == "overridden"
            and not _targets(stored, {"outcome_of", "reverses"})):
        reversed_ = True
    children = [(i, v) for i, v in enumerate(rows) if _is_outcome_child_per_core(v, vid)]
    in_effect = None
    if children:
        _, in_effect = max(children, key=lambda c: _receipt_key(c[1], c[0]))
        outcome = in_effect.get("outcome")
        verdict["outcome"] = (
            copy.deepcopy(outcome) if isinstance(outcome, dict)
            else {"status": in_effect.get("outcome_status"),
                  "resolution": in_effect.get("resolution")}
        )
    verdict["derived"] = {
        "reversed": reversed_,
        "outcome_in_effect_id": in_effect["id"] if in_effect else None,
    }
    return verdict


def read_all(rows: list[dict]) -> list[dict]:
    """Every row as core returns it."""
    return [core_read(v, rows) for v in rows]


def outcome_child(original_id: str, status: str, *, created_at: str,
                  child_id: str | None = None, service: str | None = None,
                  override: Override | None = None) -> dict:
    """The child core stores for POST /verdicts/{id}/outcome (``out-<id>``)
    or, with ``override``, for POST /verdicts/{id}/override
    (``override-<id>``, which also names the original by ``reverses``)."""
    relations = [Relation(kind="outcome_of", id=original_id, target_kind="verdict")]
    if override is not None:
        relations.insert(0, Relation(kind="reverses", id=original_id, target_kind="verdict"))
    default_id = f"override-{original_id}" if override is not None else f"out-{original_id}"
    child = Verdict(
        id=child_id or default_id,
        version=1,
        timestamp=datetime.fromisoformat(created_at.replace("Z", "+00:00")),
        producer=Producer(system="nthlayer-core"),
        subject=Subject(type="custom", ref=original_id,
                        summary=f"Outcome of verdict {original_id}", service=service),
        judgment=Judgment(action="custom", confidence=0.0, reasoning=None),
        outcome=Outcome(status=status, override=override),
        verdict_type="outcome_resolution",
        chain_depth=1,
        parent_ids=[original_id],
        service=service,
        relations=relations,
    )
    return to_dict(child)
