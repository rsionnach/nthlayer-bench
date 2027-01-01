"""What a quit waits for: the keys pressed before it, and the decisions being
sent to core [opensrm-5b6eg]."""
from __future__ import annotations

import asyncio
import contextlib
import logging

from textual.app import App
from textual.message_pump import MessagePump
from textual.worker import Worker, WorkerError

logger = logging.getLogger(__name__)

# The group of every worker that takes a decision of the operator's to core.
DECISION_WORK = "decision"

# Longest wait for the keys. They take a few turns of the event loop.
KEYS_SECONDS = 1.0


def decisions_being_sent(app: App) -> list[Worker]:
    return [work for work in app.workers if work.group == DECISION_WORK and not work.is_finished]


async def decisions_sent(app: App) -> None:
    """Wait until no decision is being sent. One may lead to the next: a retry
    reads the case, then starts the worker that sends."""
    while sending := decisions_being_sent(app):
        with contextlib.suppress(WorkerError):  # how it ended is not asked here
            await sending[0].wait()


async def earlier_keys(app: App) -> None:
    """Wait until the keys pressed before now have had their effect.

    Textual runs Ctrl+Q as soon as the app sees it. A key before it in the same
    read is then still at the focused widget, and has yet to come up to the app,
    which runs what it is bound to. That may send a message up the same way."""
    try:
        async with asyncio.timeout(KEYS_SECONDS):
            for _ in ("the keys", "their messages"):
                for node in list((app.focused or app.screen).ancestors_with_self):
                    await _caught_up(node)
    except TimeoutError:
        # A widget that is stuck must not keep the Bench open.
        logger.warning("quit_did_not_wait_for_every_key")


async def _caught_up(node: MessagePump) -> None:
    """Wait until ``node`` has handled what it has been sent so far."""
    done = asyncio.Event()
    if node.call_later(done.set):  # False for one that is closing
        await done.wait()
