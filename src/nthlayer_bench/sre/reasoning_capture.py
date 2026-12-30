"""Reasoning capture — operator notes attached to a case.

The first write path in bench. Operators select a case, type their
reasoning ("investigated, looks like the deploy"), and submit; the
note is persisted to core as an ``operator_note`` verdict linked back
to the case's anchor (``underlying_verdict``). Past notes are fetched
on each refresh so all operators viewing the case see the trail.

Verdict shape:

- ``subject.type = "custom"`` — ``operator_note`` is not in the model's
  ``VALID_SUBJECT_TYPES``.
- ``verdict_type = "operator_note"`` — RBAC §10's typed taxonomy. On the
  wire, sent and read back, it is the top-level ``type`` (common's
  ``to_dict``); there is no ``verdict_type`` key [opensrm-rnlg].
- ``relations`` — ``annotates`` the case's ``underlying_verdict``
  (verdict-wire-shape.md, decision 3) [opensrm-fl8y].
- ``parent_ids = [case.underlying_verdict]`` — the same verdict again, as
  a lineage link: notes are read back with ``get_descendants``, which
  walks ``parent_ids`` only. Drop it once core can be asked for verdicts
  by relation [opensrm-62qy].
- ``service`` — copied from the case so per-service queries surface
  the notes alongside other service-tagged verdicts.
- ``judgment.action = "flag"``, ``judgment.confidence = 1.0`` —
  operators are recording observations, not making predictions, so
  confidence is full and the action is the neutral "flag".
- ``metadata.custom.author`` — operator identity. Defaults to
  ``"operator"`` at the SRE-logic layer; the widget passes through
  whatever the app/CLI configures.

Spec: opensrm-81rn.4 (case detail with reasoning capture).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nthlayer_common.api_client import APIResult, CoreAPIClient
from nthlayer_common.verdicts import Relation, Verdict, create as verdict_create
from nthlayer_common.verdicts.serialise import to_dict

from nthlayer_bench.sre.brief import (
    AnchorVerdictMissingError,
    BriefError,
    CaseNotFoundError,
    CoreUnreachableError,
)
from nthlayer_bench.sre.operator_identity import DEFAULT_OPERATOR, UNKNOWN_AUTHOR
from nthlayer_bench.sre.thresholds import safe_dict
from nthlayer_bench.sre.verdict_fields import own_chain


@dataclass
class OperatorNote:
    """One operator-authored note attached to a case."""

    verdict_id: str
    case_id: str
    author: str
    text: str
    created_at: str  # ISO 8601


class ReasoningCaptureError(BriefError):
    """Raised when reasoning capture cannot read or write. Inherits
    :class:`BriefError` so the case-detail screen catches all SRE error
    paths through one filter."""


class NoteNotConfirmedError(CoreUnreachableError):
    """The note was sent and core did not confirm it: it may or may not hold
    it. ``verdict`` is what was sent. Sending it again under the same id is
    safe, since core keeps one copy per id."""

    def __init__(self, message: object, verdict: Verdict) -> None:
        super().__init__(message)
        self.verdict = verdict


__all__ = [
    "NoteNotConfirmedError",
    "OperatorNote",
    "ReasoningCaptureError",
    "AnchorVerdictMissingError",
    "CaseNotFoundError",
    "CoreUnreachableError",
    "fetch_case",
    "fetch_operator_notes",
    "is_operator_note",
    "submit_operator_note",
    "summarise",
    "build_operator_note_verdict",
    "submit_operator_note_verdict",
    "operator_note_from_verdict",
]


async def fetch_case(client: CoreAPIClient, case_id: str) -> dict:
    """Fetch a case dict from core.

    Public companion to :func:`fetch_operator_notes` so callers (e.g.
    the reasoning-capture panel) can cache the case for offline-submit
    via the write queue without piggy-backing on a private helper.
    """
    return await _get_case(client, case_id)


# ------------------------------------------------------------------ #
# Read path                                                            #
# ------------------------------------------------------------------ #

async def fetch_operator_notes(
    client: CoreAPIClient,
    case_id: str,
) -> list[OperatorNote]:
    """Fetch operator notes attached to a case, oldest first.

    Walks descendants of ``case["underlying_verdict"]`` and filters for
    verdicts whose role is ``operator_note``. Same lineage anchor as the
    brief and post-incident review so all three surfaces operate on a
    consistent view of the case's chain.
    """
    case = await _get_case(client, case_id)
    anchor_id = _require_anchor_id(case, case_id)
    descendants = await _get_descendants(client, anchor_id)

    notes: list[OperatorNote] = []
    # Without the notes on another case of the same breach.
    for v in own_chain(case_id, descendants):
        if not is_operator_note(v):
            continue
        notes.append(_to_operator_note(v, case_id))

    notes.sort(key=lambda n: (n.created_at, n.verdict_id))
    return notes


def is_operator_note(verdict: dict) -> bool:
    """Whether ``verdict``, as core returns it, is an operator note: by its
    ``type``. A row that says so on ``subject.type`` counts too, whatever its
    type is. That is defensive: no known producer writes one."""
    return "operator_note" in (
        verdict.get("type"), safe_dict(verdict.get("subject")).get("type")
    )


def _to_operator_note(verdict: dict, case_id: str) -> OperatorNote:
    text = safe_dict(verdict.get("judgment")).get("reasoning")
    custom = safe_dict(safe_dict(verdict.get("metadata")).get("custom"))
    author = custom.get("author")
    return OperatorNote(
        verdict_id=verdict.get("id", ""),
        case_id=case_id,
        author=author if isinstance(author, str) and author else UNKNOWN_AUTHOR,
        text="" if text is None else str(text),
        created_at=verdict.get("created_at", ""),
    )


# ------------------------------------------------------------------ #
# Write path                                                           #
# ------------------------------------------------------------------ #

# The operator role label (opensrm-4ohq owns it in operator_identity).
DEFAULT_AUTHOR = DEFAULT_OPERATOR


def build_operator_note_verdict(
    case: dict,
    text: str,
    *,
    author: str = DEFAULT_AUTHOR,
) -> Verdict:
    """Construct an ``operator_note`` verdict for a given case dict.

    Pure: no I/O. Generates a stable verdict ID at construction time so
    a queued retry under a write queue (Bead 9b) re-submits the SAME
    ID core saw on the first attempt — letting core return 409 on the
    duplicate and the queue drop the entry as already-accepted.

    Used by both the synchronous :func:`submit_operator_note` (which
    fetches the case first) and the write queue (which builds verdicts
    eagerly from the panel's cached case data).

    Raises :class:`ValueError` for empty/whitespace text and
    :class:`AnchorVerdictMissingError` when the case lacks
    ``underlying_verdict``.
    """
    stripped = text.strip()
    if not stripped:
        raise ValueError("operator note text must not be empty")

    # Normalise author at the build boundary: empty/whitespace falls
    # back to DEFAULT_AUTHOR. Without this, submit would write "" while
    # the fetch path's _to_operator_note normalises empty → "unknown" —
    # the same row would have two different author values across
    # submit-then-fetch round trips.
    normalised_author = author.strip() or DEFAULT_AUTHOR

    case_id = case.get("id", "")
    anchor_id = _require_anchor_id(case, case_id)
    service = case.get("service") or "unknown"

    verdict = verdict_create(
        subject={
            "type": "custom",
            "ref": case_id,
            "summary": summarise(stripped),
        },
        judgment={
            "action": "flag",
            "confidence": 1.0,
            "reasoning": stripped,
        },
        producer={"system": "nthlayer-bench", "instance": "operator"},
        metadata={"custom": {"author": normalised_author}},
    )
    # opensrm-saun.1.2: typed column. Operator notes ride the canonical
    # operator_note verdict type from RBAC §10.
    verdict.verdict_type = "operator_note"
    verdict.relations = [Relation(kind="annotates", id=anchor_id, target_kind="verdict")]
    verdict.parent_ids = [anchor_id]
    verdict.service = service
    return verdict


async def submit_operator_note_verdict(
    client: CoreAPIClient, verdict: Verdict
) -> APIResult:
    """Submit a pre-built operator-note verdict to core.

    Returns the raw :class:`APIResult` so callers can branch on
    ``status_code == 409`` (already accepted, drop from queue),
    ``status_code == 0`` (connection failed, keep queued), or other
    non-2xx (treated as transient by the queue today; downstream may
    later distinguish 4xx-permanent from 5xx-transient if operator
    feedback warrants).
    """
    return await client.submit_verdict(to_dict(verdict))


def operator_note_from_verdict(verdict: Verdict, case_id: str) -> OperatorNote:
    """Project a built/submitted Verdict back into an OperatorNote for
    immediate UI rendering. Used after a successful submit and after
    a successful queued-write replay."""
    custom = verdict.metadata.custom if verdict.metadata else {}
    author = custom.get("author") if isinstance(custom, dict) else None
    return OperatorNote(
        verdict_id=verdict.id,
        case_id=case_id,
        author=author if isinstance(author, str) and author else DEFAULT_AUTHOR,
        text=verdict.judgment.reasoning,
        created_at=verdict.timestamp.isoformat(),
    )


async def submit_operator_note(
    client: CoreAPIClient,
    case_id: str,
    text: str,
    *,
    author: str = DEFAULT_AUTHOR,
    verdict: Verdict | None = None,
) -> OperatorNote:
    """High-level write path: fetch the case, build the verdict,
    submit it, and project the result into an :class:`OperatorNote`.

    ``verdict`` is the note already built, by a caller that had read the case
    and stored the note before sending it: the case is not fetched again, and
    ``text`` and ``author`` are not used.

    Empty or whitespace-only ``text`` raises :class:`ValueError` —
    callers should guard at the input layer. Raises
    :class:`NoteNotConfirmedError` when core's answer to the write was lost.
    The submitted verdict
    carries the full text in ``judgment.reasoning`` and a truncated
    summary in ``subject.summary`` so the operator's wording survives
    intact for the audit trail.

    For the queue-friendly two-phase variant (fetch case once, build
    eagerly, submit later), use :func:`build_operator_note_verdict`
    + :func:`submit_operator_note_verdict` directly.
    """
    if verdict is None:
        case = await _get_case(client, case_id)
        verdict = build_operator_note_verdict(case, text, author=author)
    try:
        result = await submit_operator_note_verdict(client, verdict)
    except Exception as exc:
        # A transport error common's client does not turn into a result, such
        # as a connection dropped mid-answer (httpx.ReadError).
        raise NoteNotConfirmedError(f"{type(exc).__name__}: {exc}", verdict) from exc

    # 409: the id was made for this note, so core holds it from an attempt whose
    # answer was lost, or from another Bench that found it on disk.
    if result.ok or result.status_code == 409:
        return operator_note_from_verdict(verdict, case_id)
    # A 5xx may come from a gateway that gave up on a core that stored it. So
    # may a 429: the client retries, and returns only the last answer.
    if result.status_code in (0, 429) or result.status_code >= 500:
        raise NoteNotConfirmedError(result.detail or {"error": result.error}, verdict)
    raise ReasoningCaptureError(
        f"submit_verdict failed: {result.error} (status={result.status_code})"
    )


def summarise(text: str, *, max_len: int = 80) -> str:
    """First 80 chars of the note as a one-line summary. Carries enough
    signal for log lines, timeline entries and errors without inlining a full
    paragraph."""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1] + "…"


# ------------------------------------------------------------------ #
# Shared fetch helpers (mirror brief.py's shape)                       #
# ------------------------------------------------------------------ #

def _require_anchor_id(case: dict, case_id: str) -> str:
    """Extract the case's underlying-verdict anchor or raise an
    operator-friendly error.

    Defensive: a case missing or carrying ``None`` for
    ``underlying_verdict`` is a data-integrity issue (the case schema
    declares it ``NOT NULL``, so this can only happen on a corrupt
    payload or schema drift). Surfacing it as
    :class:`AnchorVerdictMissingError` lets the widget render the
    inline data-integrity error rather than crashing the periodic
    refresh task with an opaque ``KeyError``.
    """
    anchor_id = case.get("underlying_verdict")
    if not anchor_id:
        raise AnchorVerdictMissingError(case_id)
    return anchor_id


async def _get_case(client: CoreAPIClient, case_id: str) -> dict[str, Any]:
    result = await client.get_case(case_id)
    if result.ok:
        return result.data
    if result.status_code == 404:
        raise CaseNotFoundError(case_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise ReasoningCaptureError(
        f"get_case failed: {result.error} (status={result.status_code})"
    )


async def _get_descendants(client: CoreAPIClient, anchor_id: str) -> list[dict]:
    result = await client.get_descendants(anchor_id)
    if result.ok:
        return result.data or []
    if result.status_code == 404:
        # Anchor missing — case carries underlying_verdict but core has
        # no record. Surface explicitly so the widget can render the
        # data-integrity error rather than an empty notes list.
        raise AnchorVerdictMissingError(anchor_id)
    if result.status_code == 0:
        raise CoreUnreachableError(result.detail or {"error": result.error})
    raise ReasoningCaptureError(
        f"get_descendants failed: {result.error} (status={result.status_code})"
    )
