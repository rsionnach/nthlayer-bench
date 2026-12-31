"""Confirm an approval of a remediation proposal (opensrm-bjay).

Pushed by :class:`CaseDetailScreen` on ``a`` when the case qualifies (see
``sre/remediation_approve.py``). Shows what would be approved and takes an
optional reason. Enter confirms and dismisses with the reason text (possibly
empty); escape dismisses with ``None`` and nothing is written.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from nthlayer_bench.sre.remediation_approve import ApproveTarget, describe_approval
from nthlayer_bench.widgets.ordered_input import OrderedInput


class ApproveProposalScreen(ModalScreen[str | None]):
    """Modal: approve this proposal?"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    ApproveProposalScreen {
        align: center middle;
    }
    ApproveProposalScreen #approve-dialog {
        width: 70;
        height: auto;
        border: thick $success;
        padding: 1 2;
        background: $surface;
    }
    """

    def __init__(self, target: ApproveTarget) -> None:
        super().__init__()
        self._target = target

    def compose(self) -> ComposeResult:
        with Vertical(id="approve-dialog"):
            yield Static("Approve remediation proposal", id="approve-title", markup=False)
            # Model-authored text: markup=False (CLAUDE.md rule 3).
            yield Static(describe_approval(self._target), id="approve-proposal", markup=False)
            yield Static(
                "Respond runs the action only if its approved-actions switch"
                " (RESPOND_APPROVED_ACTIONS) is on; until it runs, a reject"
                " still stops it. The case stays open.",
                id="approve-effect",
                markup=False,
            )
            yield OrderedInput(placeholder="Reason (optional), Enter to approve, Esc to cancel",
                              id="approve-reason")

    def on_mount(self) -> None:
        self.query_one("#approve-reason", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)
