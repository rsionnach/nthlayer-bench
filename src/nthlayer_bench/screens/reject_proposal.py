"""Confirm a reject of a remediation proposal (opensrm-5rjv).

Pushed by :class:`CaseDetailScreen` on ``x`` when the case qualifies (see
``sre/remediation_reject.py``). Shows what would be rejected and takes an
optional reason. Enter confirms and dismisses with the reason text (possibly
empty); escape dismisses with ``None`` and nothing is written.
"""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import Input, Static

from nthlayer_bench.sre.remediation_reject import RejectTarget, describe_proposal
from nthlayer_bench.widgets.ordered_input import OrderedInput


EFFECT = "The proposal is overridden and the case is closed. Nothing is executed."
EFFECT_ON_APPROVED = (
    "This proposal is already approved. It is overridden and the case is closed, but"
    " the action is stopped only if respond has not started it.")


class RejectProposalScreen(ModalScreen[str | None]):
    """Modal: reject this proposal and close the case?"""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    DEFAULT_CSS = """
    RejectProposalScreen {
        align: center middle;
    }
    RejectProposalScreen #reject-dialog {
        width: 70;
        height: auto;
        border: thick $warning;
        padding: 1 2;
        background: $surface;
    }
    """

    def __init__(self, target: RejectTarget) -> None:
        super().__init__()
        self._target = target

    def compose(self) -> ComposeResult:
        with Vertical(id="reject-dialog"):
            yield Static("Reject remediation proposal", id="reject-title", markup=False)
            # Model-authored text: markup=False (CLAUDE.md rule 3).
            yield Static(describe_proposal(self._target), id="reject-proposal", markup=False)
            yield Static(
                EFFECT_ON_APPROVED if self._target.approved else EFFECT,
                id="reject-effect",
                markup=False,
            )
            yield OrderedInput(placeholder="Reason (optional), Enter to reject, Esc to cancel",
                              id="reject-reason")

    def on_mount(self) -> None:
        self.query_one("#reject-reason", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss(None)
