"""What every panel that polls core shares: the timer, the lock and the guard."""
from __future__ import annotations

import asyncio
import contextlib
import logging

from textual.css.query import NoMatches
from textual.timer import Timer

from nthlayer_bench.sre.thresholds import describe_exception

logger = logging.getLogger(__name__)

REFRESH_SECONDS = 5.0


class PollingPanel:
    """Mixin for a widget that shows something from core, refreshed on a timer.

    List it before the widget class. The panel supplies ``_do_refresh``, which
    fetches and shows, and ``_render_error``, which shows a message in its place.

    The timer does not call ``_do_refresh`` while another screen covers the
    panel, so nothing outside the panel may depend on it.

    Textual runs the mount and unmount handlers of every class a widget
    inherits from, so a panel may have its own as well.
    """

    def __init__(self, *, refresh_seconds: float = REFRESH_SECONDS) -> None:
        super().__init__()
        self._refresh_seconds = refresh_seconds
        self._timer: Timer | None = None
        # A slow core can let the next tick fire while a refresh is still
        # running. That tick is dropped, so that two never write to the same
        # widgets.
        self._refresh_lock = asyncio.Lock()
        # The failure last logged, so that one that lasts is logged once.
        self._logged_failure = ""
        # A tick was skipped while another screen covered this one, and no read
        # has started since.
        self._missed_tick = False

    def on_mount(self) -> None:
        self._timer = self.set_interval(self._refresh_seconds, self._tick)
        # Textual changes stack_updates each time the screen is covered or
        # shown. Its ScreenResume event goes to the screen, and does not reach
        # a panel on it.
        self.watch(self.screen, "stack_updates", self._catch_up)
        # The interval first fires a whole period from now; do not make the
        # operator wait for it.
        self.call_later(self.refresh_soon)

    def on_unmount(self) -> None:
        if self._timer is not None:
            self._timer.stop()
            self._timer = None

    async def _tick(self) -> None:
        """The timer's refresh, skipped while nobody can see the panel."""
        if self._in_view():
            await self._refresh()
        else:
            self._missed_tick = True

    def _catch_up(self) -> None:
        """Read at once when shown again, if a tick was missed meanwhile."""
        if self._missed_tick and self._in_view():
            self.refresh_soon()

    def _in_view(self) -> bool:
        """Whether the panel's screen is on top, or under dialogs only: those
        leave it in view. (``Screen.is_current`` is true right under any screen.)"""
        for screen in reversed(self.app.screen_stack):
            if screen in self.ancestors:
                return True
            if not screen.is_modal:
                break
        return False

    def refresh_soon(self) -> None:
        """Refresh now, without waiting for it. In a worker: awaited in the
        panel's own message loop, a slow read would hold up its keys, and
        leaving its screen, until core answered [opensrm-is3o]. (The timer
        runs its callback in a task of its own.) Closing the panel cancels it."""
        self.run_worker(self._refresh(), group="refresh")

    async def _do_refresh(self) -> None:
        raise NotImplementedError

    def _render_error(self, message: str) -> None:
        raise NotImplementedError

    async def _refresh(self) -> None:
        if self._refresh_lock.locked():
            return
        async with self._refresh_lock:
            await self._refresh_once()
            # Shown again during a read that began before it was covered.
            while self._missed_tick and self._in_view():
                await self._refresh_once()

    async def _refresh_once(self) -> None:
        self._missed_tick = False
        try:
            await self._do_refresh()
        except Exception as exc:
            # An exception leaving a timer callback or a worker ends the
            # app, and the same data would end it again on every relaunch.
            # Say so here and let the next tick try again [opensrm-9t7p,
            # opensrm-6ec6].
            failure = describe_exception(exc)
            if failure != self._logged_failure:
                logger.exception("panel_refresh_failed panel=%s", type(self).__name__)
            self._logged_failure = failure
            # The panel's own widgets are gone if it was closing.
            with contextlib.suppress(NoMatches):
                # The log goes nowhere in a default run: say what it was.
                self._render_error(f"Refresh failed ({failure}) — retrying.")
        else:
            self._logged_failure = ""
