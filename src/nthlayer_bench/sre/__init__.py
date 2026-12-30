"""SRE-facing logic modules for nthlayer-bench.

Pure async functions and dataclasses operating against ``CoreAPIClient``.
Free of UI dependencies so tests, future CLI wrappers, and HTTP handlers
can import them without dragging Textual in.
"""

from nthlayer_bench.sre.brief import (
    AnchorVerdictMissingError,
    BriefError,
    BriefState,
    CaseNotFoundError,
    CoreUnreachableError,
    PagingBrief,
    build_paging_brief,
    render_brief,
)
from nthlayer_bench.sre.escalation import (
    DEFAULT_POLL_LIMIT,
    ESCALATION_SEVERITIES,
    TOAST_BREACHING_ROWS,
    EscalationEvent,
    EscalationMonitor,
    escalation_message,
)
from nthlayer_bench.sre.thresholds import (
    BreachingBound,
    StaleReason,
    ThresholdEvaluation,
    latest_evaluations,
    parse_breaching_bounds,
)
from nthlayer_bench.sre.case_bench import (
    PRIORITY_ORDER,
    CaseBenchError,
    CaseBenchView,
    CaseSummary,
    fetch_case_bench,
    render_case_bench,
)
from nthlayer_bench.sre.operator_check import (
    OperatorCheck,
    Refusal,
    check_operator,
    decision_refusal,
    refusal_message,
)
from nthlayer_bench.sre.operator_identity import (
    DEFAULT_OPERATOR,
    OPERATOR_ENV,
    OperatorIdentity,
    is_simulator,
    note_author_label,
    operator_identity,
    resolve_operator,
    reviewer_label,
)
from nthlayer_bench.sre.reasoning_capture import (
    DEFAULT_AUTHOR,
    OperatorNote,
    ReasoningCaptureError,
    build_operator_note_verdict,
    fetch_case,
    fetch_operator_notes,
    operator_note_from_verdict,
    submit_operator_note,
    submit_operator_note_verdict,
)
from nthlayer_bench.sre.remediation_reject import (
    Ineligible,
    RejectOutcome,
    RejectResult,
    RejectTarget,
    build_reject_override,
    load_reject_target,
    reject_and_close,
    reject_target,
)
from nthlayer_bench.sre.drafts import Draft, Drafts, DraftStore
from nthlayer_bench.sre.note_store import NoteStore, default_state_dir
from nthlayer_bench.sre.write_queue import (
    DrainResult,
    PendingNote,
    WriteQueue,
)
from nthlayer_bench.sre.post_incident import (
    PostIncidentError,
    PostIncidentReview,
    ReviewState,
    TimelineEntry,
    VerdictAccuracy,
    build_post_incident_review,
    render_post_incident_review,
)
from nthlayer_bench.sre.situation_board import (
    BreachEvent,
    PortfolioSnapshot,
    SituationBoardError,
    SituationBoardView,
    fetch_situation_board,
    render_situation_board,
)

__all__ = [
    # brief
    "AnchorVerdictMissingError",
    "BriefError",
    "BriefState",
    "CaseNotFoundError",
    "CoreUnreachableError",
    "PagingBrief",
    "build_paging_brief",
    "render_brief",
    # case bench
    "PRIORITY_ORDER",
    "CaseBenchError",
    "CaseBenchView",
    "CaseSummary",
    "fetch_case_bench",
    "render_case_bench",
    # post-incident
    "PostIncidentError",
    "PostIncidentReview",
    "ReviewState",
    "TimelineEntry",
    "VerdictAccuracy",
    "build_post_incident_review",
    "render_post_incident_review",
    # situation board
    "BreachEvent",
    "PortfolioSnapshot",
    "SituationBoardError",
    "SituationBoardView",
    "fetch_situation_board",
    "render_situation_board",
    # reasoning capture
    "DEFAULT_AUTHOR",
    "OperatorNote",
    "ReasoningCaptureError",
    "build_operator_note_verdict",
    "fetch_case",
    "fetch_operator_notes",
    "operator_note_from_verdict",
    "submit_operator_note",
    "submit_operator_note_verdict",
    # operator check
    "OperatorCheck",
    "Refusal",
    "check_operator",
    "decision_refusal",
    "refusal_message",
    # operator identity
    "DEFAULT_OPERATOR",
    "OPERATOR_ENV",
    "OperatorIdentity",
    "is_simulator",
    "note_author_label",
    "operator_identity",
    "resolve_operator",
    "reviewer_label",
    # remediation reject
    "Ineligible",
    "RejectOutcome",
    "RejectResult",
    "RejectTarget",
    "build_reject_override",
    "load_reject_target",
    "reject_and_close",
    "reject_target",
    # write queue
    "DrainResult",
    "PendingNote",
    "WriteQueue",
    "NoteStore",
    "default_state_dir",
    # drafts
    "Draft",
    "DraftStore",
    "Drafts",
    # escalation
    "DEFAULT_POLL_LIMIT",
    "ESCALATION_SEVERITIES",
    "EscalationEvent",
    "EscalationMonitor",
    "TOAST_BREACHING_ROWS",
    "escalation_message",
    # thresholds
    "BreachingBound",
    "StaleReason",
    "ThresholdEvaluation",
    "latest_evaluations",
    "parse_breaching_bounds",
]
