"""Tests for ``nthlayer_bench.widgets.reasoning_capture.ReasoningCapturePanel``."""
from __future__ import annotations

import asyncio
from contextlib import contextmanager
from unittest.mock import AsyncMock, patch

import pytest
from textual.app import App, ComposeResult
from textual.events import MouseScrollDown
from textual.widgets import Input, Static

from nthlayer_bench.sre.drafts import Draft, Drafts
from nthlayer_bench.sre.operator_identity import OperatorIdentity
from nthlayer_bench.sre.reasoning_capture import (
    AnchorVerdictMissingError,
    CaseNotFoundError,
    CoreUnreachableError,
    OperatorNote,
    ReasoningCaptureError,
)
from nthlayer_bench.sre.write_queue import WriteQueue
from nthlayer_bench.widgets.reasoning_capture import ReasoningCapturePanel


class _Harness(App):
    def __init__(self, panel: ReasoningCapturePanel) -> None:
        super().__init__()
        self._panel = panel

    def compose(self) -> ComposeResult:
        yield self._panel


def _given_back(*texts: str) -> ReasoningCapturePanel:
    """A panel on a case with these notes that were not saved, oldest first."""
    drafts = Drafts()
    for text in texts:
        drafts.keep(Draft("case-123", "operator", text))
    return ReasoningCapturePanel(AsyncMock(), "case-123", drafts=drafts)


def _note(verdict_id: str, text: str = "test", author: str = "alice") -> OperatorNote:
    return OperatorNote(
        verdict_id=verdict_id,
        case_id="case-123",
        author=author,
        text=text,
        created_at="2026-04-30T10:00:00Z",
    )


# ------------------------------------------------------------------ #
# Note feed rendering                                                  #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_existing_notes_on_mount():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    notes = [
        _note("vrd-1", "first observation", author="alice"),
        _note("vrd-2", "second observation", author="bob"),
    ]
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=notes),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            labels = [
                str(label.content) for label in panel.query(".note-line")
            ]
            assert any("first observation" in line and "alice" in line for line in labels)
            assert any("second observation" in line and "bob" in line for line in labels)


@pytest.mark.asyncio
async def test_widget_renders_placeholder_when_no_notes():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            labels = [
                str(label.content) for label in panel.query(".note-line")
            ]
            assert any("(no notes yet)" in line for line in labels)


# ------------------------------------------------------------------ #
# Submit flow                                                          #
# ------------------------------------------------------------------ #

def test_a_panel_given_no_operator_writes_as_the_role_label():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    assert panel._operator() == OperatorIdentity("operator", "operator")


@pytest.mark.asyncio
async def test_widget_submits_note_via_input_and_clears_on_success():
    """End-to-end happy path: operator types a note, presses enter,
    submit_operator_note is awaited, the input clears, the notes list
    refreshes."""
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", operator=lambda: OperatorIdentity("alice@x", "alice@x"))
    app = _Harness(panel)

    submit_mock = AsyncMock(return_value=_note("vrd-new", "investigated"))
    fetch_mock = AsyncMock(return_value=[])
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=submit_mock,
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=fetch_mock,
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = " investigated, looks like the deploy "
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            submit_mock.assert_awaited_once()
            args, kwargs = submit_mock.await_args
            # client, case_id, text positional; author kwarg
            assert args[1] == "case-123"
            assert args[2] == "investigated, looks like the deploy"
            assert kwargs["author"] == "alice@x"

            # Input cleared after success.
            assert input_widget.value == ""


@pytest.mark.parametrize("typed", ["a second note", "first note, and more", ""])
@pytest.mark.parametrize("outcome", ["stored", "queued"])
@pytest.mark.asyncio
async def test_text_typed_during_a_submit_is_kept(outcome, typed):
    """The input stays editable while core answers, which can take minutes."""
    queue = WriteQueue()
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", write_queue=queue)
    answer = asyncio.Event()

    async def submit(*_args, **_kwargs):
        await answer.wait()
        if outcome == "queued":
            raise CoreUnreachableError("down")
        return _note("vrd-new", "first note")

    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note", new=submit
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_case",
        new=AsyncMock(return_value={"id": "case-123", "underlying_verdict": "vrd-a"}),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            note = panel.query_one("#note-input", Input)
            note.value = "first note"
            await note.action_submit()
            await pilot.pause()
            note.value = typed
            answer.set()
            await pilot.pause()
            await pilot.pause()
            assert not panel._submit_in_flight
            assert len(queue) == (1 if outcome == "queued" else 0)
            assert note.value == typed


@pytest.mark.asyncio
async def test_widget_drops_empty_input_silently():
    """Empty / whitespace-only submission is a no-op — never sent to
    core. Operator typing then accidentally hitting enter twice on a
    newline shouldn't post empty notes."""
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)

    submit_mock = AsyncMock()
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=submit_mock,
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "   "  # whitespace only
            await input_widget.action_submit()
            await pilot.pause()

            submit_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_widget_keeps_input_and_shows_error_on_submit_failure():
    """Connection failure during submit must keep the operator's typed
    text intact and surface an inline error — never silently lose
    operator work."""
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)

    submit_mock = AsyncMock(side_effect=CoreUnreachableError({"detail": "x"}))
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=submit_mock,
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "important observation"
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            # Input retained on error.
            assert input_widget.value == "important observation"
            # Inline error visible.
            err = str(panel.query_one("#error", Static).content)
            assert "core unreachable" in err.lower() or "unreachable" in err.lower()
            assert "try again" in err.lower()


@pytest.mark.asyncio
async def test_widget_keeps_input_on_reasoning_capture_error():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    submit_mock = AsyncMock(side_effect=ReasoningCaptureError("missing_fields"))
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=submit_mock,
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "draft"
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            assert input_widget.value == "draft"
            err = str(panel.query_one("#error", Static).content)
            assert "Submit failed" in err


@pytest.mark.asyncio
async def test_widget_double_submit_suppressed_while_in_flight():
    """Operator hammers enter — the second submission must not POST
    while the first is still in flight. Pin the in-flight guard."""
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)

    gate = asyncio.Event()
    call_count = {"n": 0}

    async def slow_submit(client, case_id, text, *, author, verdict):
        call_count["n"] += 1
        await gate.wait()
        return _note("vrd-1", text)

    with patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=slow_submit,
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "first"
            await input_widget.action_submit()
            await pilot.pause()
            # First submit blocked on gate. Try to submit again.
            input_widget.value = "second"
            await input_widget.action_submit()
            await pilot.pause()

            assert call_count["n"] == 1, "Second submit must not run while first in-flight"

            gate.set()
            await pilot.pause()
            await pilot.pause()


# ------------------------------------------------------------------ #
# Inline error states (read path)                                      #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_case_not_found():
    panel = ReasoningCapturePanel(AsyncMock(), "case-missing")
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(side_effect=CaseNotFoundError("case-missing")),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            err = str(panel.query_one("#error", Static).content)
            assert "not found" in err


@pytest.mark.asyncio
async def test_widget_renders_inline_error_for_core_unreachable():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(side_effect=CoreUnreachableError({"detail": "x"})),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            err = str(panel.query_one("#error", Static).content)
            assert "unreachable" in err.lower()


# ------------------------------------------------------------------ #
# Lifecycle                                                            #
# ------------------------------------------------------------------ #

# ------------------------------------------------------------------ #
# Bead 9b: write-queue integration                                     #
# ------------------------------------------------------------------ #

@pytest.mark.asyncio
async def test_widget_enqueues_note_when_core_unreachable_during_submit():
    """Bead 9b: instead of leaving the operator to retry by hand on
    core-unreachable, the panel builds a verdict from the cached case
    and enqueues it on the app's write queue."""
    from nthlayer_bench.sre.reasoning_capture import CoreUnreachableError

    queue = WriteQueue()
    panel = ReasoningCapturePanel(
        AsyncMock(), "case-123", operator=lambda: OperatorIdentity("alice", "a" * 64), write_queue=queue,
    )
    app = _Harness(panel)

    case = {
        "id": "case-123",
        "service": "fraud-detect",
        "underlying_verdict": "vrd-anchor-001",
        "state": "pending",
        "priority": "P1",
    }

    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_case",
        new=AsyncMock(return_value=case),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=AsyncMock(side_effect=CoreUnreachableError({"x": "y"})),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()  # first refresh populates _cached_case

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "investigated, looks like the deploy"
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            # Note was queued, input cleared.
            assert len(queue) == 1
            assert input_widget.value == ""
            queued = queue.pending()[0]
            assert queued.case_id == "case-123"
            assert queued.verdict.metadata.custom["author"] == "a" * 64
            assert queued.verdict.judgment.reasoning == (
                "investigated, looks like the deploy"
            )

            # Status surfaces the queue depth — operator's at-a-glance
            # signal that they have outstanding writes.
            status = str(panel.query_one("#status", Static).content)
            assert "Pending submission" in status
            assert "1" in status


@pytest.mark.asyncio
async def test_widget_keeps_input_when_no_cached_case_yet():
    """Edge: operator submits before the first refresh has populated
    ``_cached_case``. Without a cached case the panel can't build a
    verdict offline — fall back to inline error + keep input (legacy
    Bead 7 behaviour)."""
    from nthlayer_bench.sre.reasoning_capture import CoreUnreachableError

    queue = WriteQueue()
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", write_queue=queue)
    app = _Harness(panel)

    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_case",
        new=AsyncMock(side_effect=CoreUnreachableError({"x": "y"})),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(side_effect=CoreUnreachableError({"x": "y"})),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=AsyncMock(side_effect=CoreUnreachableError({"x": "y"})),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
            assert panel._cached_case is None  # refresh failed; no cache

            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "first note before any refresh"
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            # No queue entry, input kept.
            assert len(queue) == 0
            assert input_widget.value == "first note before any refresh"
            err = str(panel.query_one("#error", Static).content)
            assert "unreachable" in err.lower()


@pytest.mark.asyncio
async def test_widget_renders_pending_count_in_status():
    """Operator-visible "Pending submission(s): N" — read on each
    refresh after an enqueue. Pin the rendering so the operator
    always knows whether they have outstanding writes."""
    from nthlayer_bench.sre.reasoning_capture import CoreUnreachableError

    queue = WriteQueue()
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", write_queue=queue)
    app = _Harness(panel)

    case = {
        "id": "case-123",
        "service": "fraud-detect",
        "underlying_verdict": "vrd-anchor-001",
        "state": "pending",
        "priority": "P1",
    }

    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_case",
        new=AsyncMock(return_value=case),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=AsyncMock(side_effect=CoreUnreachableError({"x": "y"})),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()

            # Submit two notes — both enqueued (core unreachable).
            input_widget = panel.query_one("#note-input", Input)
            input_widget.value = "note 1"
            await input_widget.action_submit()
            await pilot.pause()
            input_widget.value = "note 2"
            await input_widget.action_submit()
            await pilot.pause()
            await pilot.pause()

            assert len(queue) == 2
            # Trigger a refresh so the pending-status renderer fires.
            await panel._refresh()
            await pilot.pause()
            status = str(panel.query_one("#status", Static).content)
            assert "Pending submissions: 2" in status


@pytest.mark.asyncio
async def test_widget_skips_reentrant_refresh_when_previous_in_flight():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    gate = asyncio.Event()
    call_count = {"n": 0}

    async def slow_do_refresh():
        call_count["n"] += 1
        await gate.wait()

    panel._do_refresh = slow_do_refresh  # type: ignore[method-assign]

    first = asyncio.create_task(panel._refresh())
    await asyncio.sleep(0)
    await panel._refresh()
    assert call_count["n"] == 1
    gate.set()
    await first
    assert call_count["n"] == 1


@pytest.mark.asyncio
async def test_widget_unmount_stops_refresh_timer():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    app = _Harness(panel)
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=[]),
    ):
        async with app.run_test() as pilot:
            await pilot.pause()
            assert panel._timer is not None
            await panel.remove()
            await pilot.pause()
            assert panel._timer is None


@pytest.mark.asyncio
async def test_widget_names_notes_through_the_operator_identity():
    """opensrm-ss3b: every rendered note's author goes through
    note_author_label with the panel's own identity."""
    from unittest.mock import MagicMock

    from nthlayer_bench.sre.operator_identity import note_author_label

    own = OperatorIdentity("alice", "a" * 64)
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", operator=lambda: own)
    app = _Harness(panel)
    notes = [_note("vrd-1", author="a" * 64), _note("vrd-2", author="bob")]
    spy = MagicMock(side_effect=note_author_label)
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(return_value=notes),
    ), patch("nthlayer_bench.widgets.reasoning_capture.note_author_label", new=spy):
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.pause()
    assert [c.args for c in spy.call_args_list][:2] == [("a" * 64, own), ("bob", own)]


# ------------------------------------------------------------------ #
# A refresh leaves the list where the reader put it (opensrm-mya5)     #
# ------------------------------------------------------------------ #

@contextmanager
def _core_notes(notes: list[OperatorNote]):
    """The panel's reads, answered with whatever ``notes`` holds by then."""
    with patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_case",
        new=AsyncMock(return_value={"id": "case-123", "underlying_verdict": "vrd-a"}),
    ), patch(
        "nthlayer_bench.widgets.reasoning_capture.fetch_operator_notes",
        new=AsyncMock(side_effect=lambda *_: list(notes)),
    ):
        yield


def _shown(panel: ReasoningCapturePanel) -> list[str]:
    return [str(line.content).rsplit(" ", 1)[-1] for line in panel.query(".note-line")]


@pytest.mark.asyncio
async def test_the_list_opens_at_the_newest_note_and_stays_where_it_is_put():
    notes = [_note(f"vrd-{i}", f"n{i}") for i in range(40)]
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            assert notes_list.max_scroll_y > 0
            assert notes_list.scroll_offset.y == notes_list.max_scroll_y

            notes_list.scroll_to(y=5, animate=False)
            await pilot.pause()
            first = panel.query(".note-line").first()
            await panel._refresh()
            await pilot.pause()
            assert notes_list.scroll_offset.y == 5
            assert panel.query(".note-line").first() is first  # nothing rebuilt

            notes.append(_note("vrd-40", "n40"))
            await panel._refresh()
            await pilot.pause()
            assert _shown(panel) == [f"n{i}" for i in range(41)]
            assert panel.query(".note-line").first() is first
            assert notes_list.scroll_offset.y == 5  # someone reading is left alone

            # One that was queued comes late, and sorts between two others.
            notes.insert(38, _note("vrd-late", "late"))
            await panel._refresh()
            await pilot.pause()
            assert _shown(panel) == [note.text for note in notes]
            assert notes_list.scroll_offset.y == 5

            notes_list.scroll_end(animate=False)
            await pilot.pause()
            notes.append(_note("vrd-41", "n41"))
            await panel._refresh()
            await pilot.pause()
            assert notes_list.scroll_offset.y == notes_list.max_scroll_y  # at the end: followed


@pytest.mark.parametrize("keys, follows", [
    ([], True),
    (["down"], True),
    (["up", "down", "down"], True),
    (["pageup", "pagedown", "pagedown"], True),
    (["end"], True),
    (["up"], False),
    (["home"], False),
])
@pytest.mark.asyncio
async def test_the_list_follows_new_notes_only_from_its_end(keys, follows):
    notes = [_note(f"vrd-{i}", f"n{i}") for i in range(40)]
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            notes_list.focus()
            await pilot.press(*keys)
            await pilot.wait_for_animation()
            await pilot.pause()
            before = notes_list.scroll_offset.y
            notes.append(_note("vrd-new", "new"))
            await panel._refresh()
            await pilot.pause()
            assert (notes_list.scroll_offset.y == notes_list.max_scroll_y) is follows
            assert follows or notes_list.scroll_offset.y == before


@pytest.mark.asyncio
async def test_the_wheel_at_the_end_still_follows_new_notes():
    """On Textual 6 the wheel drops the anchor; CI runs this on that floor."""
    notes = [_note(f"vrd-{i}", f"n{i}") for i in range(40)]
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            for _ in range(3):
                notes_list.post_message(MouseScrollDown(notes_list, 1, 1, 0, 1, 0, False, False, False))
            await pilot.pause()
            await pilot.wait_for_animation()
            for i in range(2):
                notes.append(_note(f"vrd-new{i}", "new"))
                await panel._refresh()
                await pilot.pause()
            assert notes_list.scroll_offset.y == notes_list.max_scroll_y


@pytest.mark.asyncio
async def test_a_refresh_does_not_stop_a_reader_who_is_leaving_the_end():
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes([_note(f"vrd-{i}", f"n{i}") for i in range(40)]):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            notes_list.scroll_to(y=0, duration=0.3, immediate=True)
            assert notes_list.scroll_y == notes_list.max_scroll_y  # on its way, not yet moved
            await panel._refresh()
            await pilot.wait_for_animation()
            assert notes_list.scroll_offset.y == 0


@pytest.mark.parametrize("keys", [["down"], ["pagedown"], ["up", "down", "down"]])
@pytest.mark.asyncio
async def test_down_at_the_end_still_follows_when_the_list_then_shrinks(keys):
    """A wrapped error or a smaller terminal moves the end before the next note."""
    notes = [_note(f"vrd-{i}", f"n{i}") for i in range(40)]
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            notes_list.focus()
            await pilot.press(*keys)
            await pilot.wait_for_animation()
            await pilot.resize_terminal(80, 15)
            await pilot.pause()
            notes.append(_note("vrd-new", "new"))
            await panel._refresh()
            await pilot.pause()
            assert notes_list.scroll_offset.y == notes_list.max_scroll_y


@pytest.mark.parametrize("keys", [["down"], ["pagedown"]])
@pytest.mark.asyncio
async def test_down_scrolls_a_list_that_is_not_at_its_end(keys):
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes([_note(f"vrd-{i}", f"n{i}") for i in range(40)]):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            notes_list = panel.query_one("#notes-list")
            notes_list.focus()
            await pilot.press("home")
            await pilot.wait_for_animation()
            await pilot.press(*keys)
            await pilot.wait_for_animation()
            assert notes_list.scroll_offset.y > 0


@pytest.mark.asyncio
async def test_many_unsaved_notes_leave_room_for_the_list():
    # The oldest goes into the input.
    panel = _given_back(*(f"{i}" + "x" * 150 for i in range(7)))
    with _core_notes([]):
        async with _Harness(panel).run_test(size=(36, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            assert "4 more" in str(panel.query_one("#error").content)
            assert panel.query_one("#notes-box").region.height >= 3
            assert panel.query_one("#error").region.bottom <= panel.region.bottom


@pytest.mark.parametrize("count", [0, 2])
@pytest.mark.asyncio
async def test_a_short_list_starts_at_the_top_and_leaves_the_input_in_place(count):
    notes = [_note(f"vrd-{i}", f"n{i}") for i in range(count)]
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test(size=(80, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            box = panel.query_one("#notes-box")
            assert panel.query(".note-line").first().region.y == box.region.y
            at = panel.query_one("#note-input").region.y
            assert at == box.region.bottom

            notes.extend(_note(f"vrd-x{i}", f"x{i}") for i in range(40))
            await panel._refresh()
            await pilot.pause()
            assert panel.query_one("#note-input").region.y == at
            notes_list = panel.query_one("#notes-list")
            assert notes_list.scroll_offset.y == notes_list.max_scroll_y > 0


@pytest.mark.asyncio
async def test_a_long_unsaved_note_is_shown_short_and_comes_back_whole():
    # The oldest goes into the input.
    panel = _given_back("oldest", "n" * 80, "x" * 500)
    with _core_notes([]), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note", new=AsyncMock()
    ):
        async with _Harness(panel).run_test(size=(36, 24)) as pilot:
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            shown = str(panel.query_one("#error").content)
            assert "n" * 80 in shown and "x" * 79 + "…" in shown
            assert panel.query_one("#notes-list").region.height > 0
            assert panel.query_one("#error").region.bottom <= panel.region.bottom
            note = panel.query_one("#note-input", Input)
            for text in ("another", "n" * 80):
                note.value = text
                await note.action_submit()
                await pilot.pause()
            assert note.value == "x" * 500


@pytest.mark.asyncio
async def test_the_list_follows_what_core_holds():
    notes: list[OperatorNote] = []
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    with _core_notes(notes):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            for held in ([], ["b"], ["a", "b"], ["a"], []):
                notes[:] = [_note(f"vrd-{t}", t) for t in held]
                await panel._refresh()
                await pilot.pause()
                assert _shown(panel) == (held or ["yet)"])


# ------------------------------------------------------------------ #
# A note that was not saved is never lost (opensrm-ga2a)               #
# ------------------------------------------------------------------ #

@pytest.mark.parametrize("failure", [
    CaseNotFoundError("case-123"),
    AnchorVerdictMissingError("vrd-a"),
    ReasoningCaptureError("refused"),
    CoreUnreachableError("down"),  # no queue: nothing to hold the note
    RuntimeError("boom"),
])
@pytest.mark.parametrize("typed, left, said", [
    ("first note", "first note", "Note kept"),
    (" first note ", " first note ", "Note kept"),
    ("", "first note", "Note kept"),
    ("  ", "first note", "Note kept"),
    ("a second note", "a second note", "first note"),
])
@pytest.mark.asyncio
async def test_a_refused_note_is_kept_or_shown(failure, typed, left, said):
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    answer = asyncio.Event()

    async def refuse(*_args, **_kwargs):
        await answer.wait()
        raise failure

    with _core_notes([]), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note", new=refuse
    ):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            note = panel.query_one("#note-input", Input)
            note.value = "first note"
            await note.action_submit()
            await pilot.pause()
            note.value = typed
            answer.set()
            await pilot.pause()
            await panel._refresh()
            await pilot.pause()
            message = str(panel.query_one("#error").content)
            assert note.value == left
            if note.value != typed:  # put back: typing goes on at its end
                assert note.cursor_position == len(left)
            assert said in message
            assert ("Note kept" in message) == (left.strip() == "first note")
            gone = isinstance(failure, (CaseNotFoundError, AnchorVerdictMissingError))
            assert ("not found" in message) == gone  # what, not only its id
            assert not (gone and "try again" in message)
            assert str(panel.query_one("#status").content) == ""  # not "Submitting…"


@pytest.mark.asyncio
async def test_an_unsaved_note_outlives_the_text_typed_over_it():
    """Only the panel still holds it, so clearing the input, a refresh, a
    failed refresh and another submit must each leave it on screen."""
    panel = ReasoningCapturePanel(AsyncMock(), "case-123")
    answer = asyncio.Event()
    refused = {"first", "second"}

    async def submit(_client, _case_id, text, **_kwargs):
        await answer.wait()
        if text in refused:
            raise ReasoningCaptureError("refused")

    def error() -> str:
        return str(panel.query_one("#error").content)

    async def send(text: str, typed_meanwhile: str) -> None:
        answer.clear()
        note.value = text
        await note.action_submit()
        await pilot.pause()
        note.value = typed_meanwhile
        answer.set()
        await pilot.pause()

    with _core_notes([]), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note", new=submit
    ):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            note = panel.query_one("#note-input", Input)
            await send("first", "second")
            await send("second", "third")
            assert "first" in error() and "second" in error()

            note.value = ""
            await pilot.pause()
            assert "first" in error() and "second" in error()
            assert "" not in error().splitlines()  # no blank line above them
            panel._render_error("Core unreachable — retrying.")
            assert "first" in error() and "second" in error()

            # Never over what the operator is typing.
            await send("another", "fourth")
            assert note.value == "fourth"
            assert "first" in error() and "second" in error()

            # Each comes back once the input is free, oldest first.
            await send("third", "third")
            assert (note.value, note.cursor_position) == ("first", len("first"))
            assert str(panel.query_one("#status").content) == ""  # not "Submitting…"
            assert "first" not in error() and "second" in error()
            refused.clear()
            await send("first", "")
            assert note.value == "second"
            await panel._refresh()
            await pilot.pause()
            assert "second" not in error() and "not saved" in error()

            note.value = ""  # the operator does not want it after all
            await pilot.pause()
            assert (note.value, error()) == ("", "")


@pytest.mark.asyncio
async def test_an_unsaved_note_typed_again_is_not_unsaved_twice():
    panel = _given_back("first")
    with _core_notes([]), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note", new=AsyncMock()
    ):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            note = panel.query_one("#note-input", Input)
            note.value = "first"
            await note.action_submit()
            await pilot.pause()
            assert (note.value, str(panel.query_one("#error").content)) == ("", "")


@pytest.mark.parametrize("which", [0, 1, 2])
@pytest.mark.asyncio
async def test_any_note_that_quitting_would_lose_is_mentioned(which):
    panel = _given_back("in the input", "second", "third")
    with _core_notes([]):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            await panel._refresh()
            assert [draft.text for draft in panel._unsaved] == ["second", "third"]
            [panel._draft, *panel._unsaved][which].store_error = "disk full"
            await panel._refresh()
            assert "disk full" in str(panel.query_one("#error").content)


@pytest.mark.asyncio
async def test_a_note_that_cannot_be_queued_is_kept():
    """Its verdict cannot be built: the case names no verdict to attach it to."""
    queue = WriteQueue()
    panel = ReasoningCapturePanel(AsyncMock(), "case-123", write_queue=queue)
    with _core_notes([]), patch(
        "nthlayer_bench.widgets.reasoning_capture.submit_operator_note",
        new=AsyncMock(side_effect=CoreUnreachableError("down")),
    ):
        async with _Harness(panel).run_test() as pilot:
            await pilot.pause()
            await panel._refresh()
            panel._cached_case = {"id": "case-123"}
            note = panel.query_one("#note-input", Input)
            note.value = "a note"
            await note.action_submit()
            await pilot.pause()
            assert (note.value, len(queue)) == ("a note", 0)
            assert "Note kept" in str(panel.query_one("#error").content)
            assert str(panel.query_one("#status").content) == ""
