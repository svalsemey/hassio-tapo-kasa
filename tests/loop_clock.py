"""Clock of the event loop for the tests of the live video, moved by hand.

The client waits by the clock of the event loop: its timers, its time limits
and its pauses. stopped_clock() stops that clock for the running loop, so that
no test waits for real and each one knows the very second at which something
happens. async_pass() moves it, from one timer to the next one due, and lets
everything that follows from each of them arrive before it goes on.

While the clock is stopped, nothing that waits for a time ends by itself: a
test starts it as a task, moves the clock, then looks at the task.
"""

import asyncio
from collections.abc import Generator
from contextlib import contextmanager
from math import ceil, inf
from unittest.mock import patch

from homeassistant.util.async_ import get_scheduled_timer_handles

from .wire_rtsp import async_settle


class LoopClock:
    """Time of an event loop, in whole seconds at the start."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        """Begin a little after the present of the loop."""
        self._loop = loop
        self.now = float(ceil(loop.time()))

    def __call__(self) -> float:
        """Return the time, as the loop asks for it."""
        return self.now

    @property
    def timers(self) -> list[float]:
        """Return the times of the timers that are set, the first one due first."""
        return sorted(
            timer.when()
            for timer in get_scheduled_timer_handles(self._loop)
            if not timer.cancelled()
        )

    async def async_pass(self, seconds: float) -> None:
        """Let time pass, every timer due by then included."""
        end = self.now + seconds
        await async_settle()
        while (timers := self.timers) and timers[0] <= end:
            self.now = max(self.now, timers[0])
            await async_settle()
        self.now = end
        await async_settle()


@contextmanager
def stopped_clock() -> Generator[LoopClock]:
    """Stop the clock of the running event loop within the context."""
    loop = asyncio.get_running_loop()
    with (
        patch.object(loop, "time", clock := LoopClock(loop)),
        # A loop in debug mode would take each move of the clock for a slow task.
        patch.object(loop, "slow_callback_duration", inf),
    ):
        yield clock
