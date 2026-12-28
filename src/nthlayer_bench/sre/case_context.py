"""The context of a case: where its service's manifest says to look.

Correlate resolves the breached service's runbook, documentation and breached
SLO queries when it builds the snapshot that opens an incident, and stores
them there (``data.context``, workers ``correlate/context.py``,
opensrm-tko8.4). This finds a case's snapshot and shows the items, each with
the manifest field it came from, and how many changes the snapshot holds.

The case's own chain names the snapshot (``verdict_fields.trigger_ids``), so
nothing is guessed from times or services. Core has no read by id for an
assessment, so it is looked for among the service's snapshots, newest first.

No Textual. Design:
``nthlayer/docs/superpowers/specs/2026-12-16-deterministic-context-design.md``.
"""
from __future__ import annotations

from collections.abc import Collection

from nthlayer_common.api_client import CoreAPIClient

from nthlayer_bench.sre.brief import BriefError
from nthlayer_bench.sre.thresholds import one_line, safe_dict
from nthlayer_bench.sre.verdict_fields import nonempty_str

SNAPSHOT_KIND = "correlation_snapshot"
# How many of the newest snapshots to look through: a case under work is
# nearly always in the first page. The second is core's cap (server.py
# LIMIT_CAP); a snapshot older than that is not found.
PAGES = (100, 1000)


async def find_snapshot(
    client: CoreAPIClient, service: str, ids: Collection[str]
) -> dict | None:
    """The snapshot of ``service`` whose id is in ``ids``, or None when core
    holds none (the breach fallback opened the incident, or core has deleted
    the snapshot since). Raises BriefError when core refuses the read."""
    for limit in PAGES:
        result = await client.get_assessments(service=service, kind=SNAPSHOT_KIND, limit=limit)
        if not result.ok:
            raise BriefError(f"get_assessments failed: {result.error} (status={result.status_code})")
        rows = result.data if isinstance(result.data, list) else []
        for row in rows:
            if safe_dict(row).get("id") in ids:
                return row
        if len(rows) < limit:
            break
    return None


def render_context(snapshot: dict, service: str) -> str:
    """The Context block for a case on ``service``, or "" when the snapshot
    holds no context item that can be shown."""
    data = safe_dict(snapshot.get("data"))
    items = data.get("context")
    lines = [line for item in (items if isinstance(items, list) else [])
             if (line := _item_line(safe_dict(item), service)) is not None]
    if not lines:
        return ""
    changes = _changes_line(data)
    return "\n  ".join(["Context", *lines, *([changes] if changes else [])])


def _item_line(item: dict, service: str) -> str | None:
    title, ref = nonempty_str(item.get("title")), _on_one_line(item.get("ref"))
    if title is None or not ref:
        return None
    applies_to = nonempty_str(safe_dict(item.get("applies_to")).get("service"))
    # A snapshot can hold breaches of several services.
    where = f" ({one_line(applies_to)})" if applies_to not in (None, service) else ""
    source = nonempty_str(item.get("source"))
    # "manifest:ownership.runbook": the rule's input, then the field.
    came_from = f"  ({one_line(source.replace(':', ': ', 1))})" if source else ""
    return f"{one_line(title)}{where}  {ref}{came_from}"


def _on_one_line(ref: object) -> str:
    """A URL or a query in full; a query's line breaks and indents as spaces."""
    return one_line(" ".join(ref.split())) if isinstance(ref, str) else ""


def _changes_line(data: dict) -> str | None:
    """How many changes correlate found before the breach, and how far the
    count can be trusted (workers ``correlate/change_lookup.py`` statuses).
    None for a snapshot from before correlate looked for changes."""
    changes, lookup = data.get("change_candidates"), safe_dict(data.get("change_lookup"))
    if not isinstance(changes, list):
        return None
    # correlate also keeps those of the first minute after it, for clocks that differ.
    before = [c for c in changes if not _after_the_breach(safe_dict(c))]
    status = lookup.get("status")
    if status == "failed":
        return "Changes  not known: correlate could not read them"
    if status == "capped" and not before:
        return "Changes  not known: there were too many for correlate to read"
    count = f"at least {len(before)}" if status == "capped" else str(len(before) or "none")
    partly = " (not every dependency was searched)" if status == "partial" else ""
    return f"Changes  {count} {_before_the_breach(lookup.get('lookback_seconds'))}{partly}"


def _after_the_breach(change: dict) -> bool:
    seconds = change.get("seconds_before_anchor")
    return isinstance(seconds, (int, float)) and seconds < 0


def _before_the_breach(seconds: object) -> str:
    if not isinstance(seconds, int) or isinstance(seconds, bool) or seconds <= 0:
        return "before the breach"
    amount, unit = (seconds // 60, "minute") if seconds % 60 == 0 else (seconds, "second")
    return f"in the {amount} {unit}{'' if amount == 1 else 's'} before the breach"
