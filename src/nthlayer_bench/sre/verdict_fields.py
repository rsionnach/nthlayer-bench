"""Reading a verdict, or a case's chain of them, as core returns it.

Core checks that a verdict's ``id``, ``type`` and ``created_at`` are strings
and stores the rest as sent, so every other field may be missing or of any
type: each reader here gives a usable value or says there is none.

Pure: no I/O and no Textual.
"""
from __future__ import annotations

from typing import Any

from nthlayer_bench.sre.thresholds import safe_dict

RESPOND_SYSTEM = "nthlayer-respond"


def nonempty_str(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def is_from_respond(verdict: dict) -> bool:
    """Whether respond wrote ``verdict``."""
    return safe_dict(verdict.get("producer")).get("system") == RESPOND_SYSTEM


def custom_of(verdict: dict) -> dict:
    """``metadata.custom``, or ``{}`` where a verdict has none to read."""
    return safe_dict(safe_dict(verdict.get("metadata")).get("custom"))


def result_of(verdict: dict) -> dict:
    """The answer of the respond agent that wrote ``verdict``, by field, or
    ``{}`` (a degraded verdict has none; workers ``respond/agents/base.py``)."""
    return safe_dict(custom_of(verdict).get("result"))


def is_degraded(verdict: dict) -> bool:
    """Whether the respond agent failed, and wrote its error as the reasoning
    (workers ``respond/agents/base.py::_degraded_verdict``)."""
    tags = safe_dict(verdict.get("judgment")).get("tags")
    return isinstance(tags, list) and "degraded" in tags


def approval_result_of(remediation: dict) -> str | None:
    """What respond says became of an approved action, or None when
    ``remediation`` is not that but a proposal. Only the first names an
    ``approved_action`` (workers ``respond/worker.py::_emit_approval_verdict``)."""
    if "approved_action" not in custom_of(remediation):
        return None
    return subject_summary_of(remediation) or "not described"


def severity_of(triage: dict) -> int | None:
    """The severity respond's triage gave, or None: never one made up."""
    severity = result_of(triage).get("severity")
    return severity if isinstance(severity, int) and not isinstance(severity, bool) else None


def confidence_of(verdict: dict) -> float | None:
    """``judgment.confidence``, or None when it is not a number from 0 to 1."""
    value = safe_dict(verdict.get("judgment")).get("confidence")
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # Compared before it is converted: float() raises on a huge integer. A NaN
    # is in no range.
    return float(value) if 0.0 <= value <= 1.0 else None


def reasoning_of(verdict: dict) -> str | None:
    return nonempty_str(safe_dict(verdict.get("judgment")).get("reasoning"))


def subject_type_of(verdict: dict) -> str | None:
    return nonempty_str(safe_dict(verdict.get("subject")).get("type"))


def subject_summary_of(verdict: dict) -> str | None:
    return nonempty_str(safe_dict(verdict.get("subject")).get("summary"))


def case_of(verdict: dict) -> str | None:
    """The id of the case ``verdict`` was written on, or None when it names none.

    Every verdict of respond's names its incident in ``subject.ref``, and
    respond opens an incident's case, as it opens every case, under
    ``case-<incident id>`` (workers ``respond/worker.py::_case_id``). An
    operator's note names the case itself. A breach verdict is not written on
    a case, and an approval or an outcome names only its parent."""
    ref = nonempty_str(safe_dict(verdict.get("subject")).get("ref"))
    if ref is None:
        return None
    if is_from_respond(verdict):
        return f"case-{ref}"
    return ref if verdict.get("type") == "operator_note" else None


def own_chain(case_id: str, chain: list[dict]) -> list[dict]:
    """``chain`` (a case's anchor and its descendants) without what belongs to
    another case, in the same order [opensrm-ohn6].

    Two cases can be anchored on one breach: respond opens a second incident
    for a snapshot that holds a breach with an incident and one without, and
    anchors its case on the snapshot's first breach. The descendants of that
    breach are then both incidents' verdicts. Left out are the verdicts written
    on another case, and each row (an approval, an outcome) whose parents in
    the chain are all left out. A row that is not a verdict is left out too.
    """
    rows = [v for v in chain if isinstance(v, dict)]
    ids = {v.get("id") for v in rows}
    others = {v.get("id") for v in rows if case_of(v) not in (None, case_id)}
    # A row can hang off one that this loop has just left out, so repeat until
    # a round finds none.
    while found := {v.get("id") for v in rows if _hangs_only_off(v, others, ids)} - others:
        others |= found
    return [v for v in rows if v.get("id") not in others]


def _hangs_only_off(verdict: dict, others: set, chain_ids: set) -> bool:
    """Whether ``verdict`` has parents in the chain and all are in ``others``.
    A parent outside the chain (a snapshot, or an anchor the caller did not
    pass) says nothing about whose it is."""
    parents = _parents(verdict) & chain_ids
    return bool(parents) and parents <= others


def _parents(verdict: dict) -> set[str]:
    parents = verdict.get("parent_ids")
    return {p for p in parents if isinstance(p, str)} if isinstance(parents, list) else set()


def triggers_outside_chain(case_id: str, chain: list[dict]) -> frozenset[str]:
    """The ids respond's verdicts on case ``case_id`` name as what opened its
    incident (``lineage.context``, workers ``respond/agents/base.py::_submit_verdict``),
    without those in ``chain``: correlate's snapshot, when it opened the
    incident, and the breaches in it that the case is not anchored on."""
    ids: set[str] = set()
    for verdict in chain:
        if case_of(verdict) == case_id:
            named = safe_dict(verdict.get("lineage")).get("context")
            ids.update(i for i in (named if isinstance(named, list) else []) if isinstance(i, str))
    return frozenset(ids - {v.get("id") for v in chain})
