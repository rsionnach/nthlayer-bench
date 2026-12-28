"""Textual screens for the bench TUI.

A screen owns a full-viewport view: situation board, track record, case
bench, case detail. Widgets compose into screens; the app pushes/pops screens to
navigate. Keeping screens out of ``widgets/`` makes navigation routes
easy to find.
"""

from nthlayer_bench.screens.case_bench import CaseBenchScreen
from nthlayer_bench.screens.case_detail import CaseDetailScreen
from nthlayer_bench.screens.case_review import CaseReviewScreen
from nthlayer_bench.screens.situation_board import SituationBoardScreen
from nthlayer_bench.screens.track_record import TrackRecordScreen

__all__ = [
    "CaseBenchScreen",
    "CaseDetailScreen",
    "CaseReviewScreen",
    "SituationBoardScreen",
    "TrackRecordScreen",
]
